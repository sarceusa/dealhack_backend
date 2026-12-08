"""Parsers for the client's reference Word files, tested on synthetic documents (no client data in the repo)."""
import tempfile
from pathlib import Path

import docx
from django.test import SimpleTestCase

from dealhack.reference_parsing import parse_approved_copy, parse_listing_info


def write_docx(folder, name, lines, styles=None):
    document = docx.Document()
    for index, line in enumerate(lines):
        document.add_paragraph(line, style=(styles or {}).get(index))
    path = Path(folder) / name
    document.save(str(path))
    return path


class ListingInfoParseTest(SimpleTestCase):
    def test_fields_and_flags(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_docx(folder, '07_Example_Brand_Relaunch_Final.docx', [
                'Approved:\tWebsite, Facebook, Instagram, BBS, etc.',
                'BBS Listing:\tDiamond (Auto Renew Once then cancel – Email me)',
                'Email Blast:\tPM - Dec 9th',
                'Website Title:', 'W' * 150,
                'BBS & All Other Sites Title (<70 characters):', 'Short BBS Title',
                'BBS Subtitle:\xa0', 'Sub',
                'Description:', 'Website: Company Profile +', 'All Other Sites: Intro +',
                'This SaaS Company is Represented by:', 'Brand.com', 'SaaS Business Brokers',
            ])
            row = parse_listing_info(path, 7)
        self.assertEqual(row['referenceId'], 'DH-LIST-007')
        self.assertTrue(row['isRelaunch'])
        self.assertEqual(row['bbs']['tierFromSource'], 'Diamond')
        self.assertEqual(row['titles']['bbs'], 'Short BBS Title')
        self.assertEqual(row['titles']['websiteCharacterCount'], 150)
        self.assertEqual(row['representation'], {'introRaw': 'This SaaS Company is Represented by:',
                                                 'brokerageRaw': 'Brand.com', 'brokerDescriptionRaw': 'SaaS Business Brokers'})
        self.assertEqual(row['descriptionInstructions']['otherSitesRaw'], 'All Other Sites: Intro +')
        codes = {f['code'] for f in row['validationFlags']}
        self.assertEqual(codes, {'website_title_over_140', 'blast_year_unconfirmed', 'diamond_renewal_variant'})


class ApprovedCopyParseTest(SimpleTestCase):
    def test_sections(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_docx(folder, 'Example OM Relaunch 2nd DT - APPROVED CLEAN.docx', [
                'Example OM Relaunch 2nd DT', 'SOURCE STATUS: approved',
                'Marketplace Content', 'First paragraph.', 'Second paragraph.', 'CODE NAME: Project Test',
                'Company Overview', 'Intro text.', 'Business Model', 'Model text.', 'SBA Pre-Qualification', 'SBA text.',
                'Operations', 'Ops text.', 'Business Broker Takeaways:', '1. Point one', 'Summary', 'Summary text.',
                'Code Name: Project Test', 'SELLER INTERVIEW RESPONSES', 'OPERATIONS', 'Not listing copy.',
            ], styles={0: 'Title', 2: 'Heading 1', 6: 'Heading 1'})
            row = parse_approved_copy(path)
        self.assertEqual((row['deal_label'], row['version_label'], row['is_relaunch']), ('Example', 'Relaunch 2nd DT', True))
        self.assertEqual(row['marketplace'], 'First paragraph.\n\nSecond paragraph.')
        self.assertEqual(row['code_name'], 'Project Test')
        self.assertEqual(row['overview'], {'intro': 'Intro text.', 'businessModel': 'Model text.', 'sbaFinancing': 'SBA text.',
                                           'operations': 'Ops text.', 'brokerTakeaways': '1. Point one',
                                           'summary': 'Summary text.'})
