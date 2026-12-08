from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from interviews import services
from interviews.library import library_key, parse_legacy_docx
from interviews.models import Interview, Question, QuestionTemplate

# Interviews a seller has not seen yet; only these may be cleaned automatically.
UNSENT = (Interview.Status.GENERATED, Interview.Status.EDITED, Interview.Status.APPROVED)


class Command(BaseCommand):
    help = ('Import the historical seller-interview questionnaires (.docx) into the question library. Idempotent. '
            'Answers left in completed legacy interviews are skipped.')

    def add_arguments(self, parser):
        parser.add_argument('folder')
        parser.add_argument('--verbose-skips', action='store_true', help='List every skipped line (past-seller answers).')
        parser.add_argument('--fix-drafts', action='store_true',
                            help='Remove questions that are no longer in the library from interviews not yet sent '
                                 'to a seller. Without it, affected interviews are only listed.')

    def handle(self, *args, folder, verbose_skips, fix_drafts, **options):
        root = Path(folder)
        files = sorted(p for p in root.glob('*.docx') if not p.name.startswith('~$'))
        if not files:
            raise CommandError(f'No .docx files in {root}')
        total, removed_prompts = 0, set()
        for path in files:
            key = library_key(path.name)
            skipped = []
            rows = parse_legacy_docx(path, skipped)
            sections = {}
            with transaction.atomic():
                old = set(QuestionTemplate.objects.filter(industry_key=key).values_list('prompt', flat=True))
                QuestionTemplate.objects.filter(industry_key=key).delete()
                for position, (section, prompt) in enumerate(rows):
                    sections.setdefault(section, len(sections))
                    QuestionTemplate.objects.get_or_create(
                        industry_key=key, section_title=section[:200], prompt=prompt,
                        defaults={'section_position': sections[section], 'position': position, 'source_file': path.name[:255]},
                    )
            removed_prompts |= old - {prompt for _, prompt in rows}
            total += len(rows)
            note = f' ({len(skipped)} answer lines skipped)' if skipped else ''
            changed = f' [was {len(old)}]' if old and len(old) != len(rows) else ''
            self.stdout.write(f'{key}: {len(rows)} questions{changed}{note}')
            if verbose_skips:
                for line in skipped:
                    self.stdout.write(f'    skipped: {line[:100]}')
        self.stdout.write(self.style.SUCCESS(f'Imported {total} questions from {len(files)} files.'))
        if removed_prompts:
            self.clean_drafts(removed_prompts, fix_drafts)

    def clean_drafts(self, removed_prompts, fix):
        stale = Question.objects.filter(prompt__in=removed_prompts, interview__status__in=UNSENT,
                                        answer_state=Question.AnswerState.OPEN)
        by_interview = {}
        for question in stale.select_related('interview__deal'):
            by_interview.setdefault(question.interview, []).append(question)
        sent = Question.objects.filter(prompt__in=removed_prompts).exclude(interview__status__in=UNSENT)
        sent_deals = sorted({q.interview.deal.code for q in sent.select_related('interview__deal')})
        if not by_interview and not sent_deals:
            return
        self.stdout.write(f'\n{len(by_interview)} unsent interview(s) contain questions removed from the library:')
        for interview, questions in by_interview.items():
            self.stdout.write(f'  {interview.deal.code} {interview.deal.company_name}: {len(questions)} question(s)')
            if fix:
                with transaction.atomic():
                    Question.objects.filter(id__in=[q.id for q in questions]).delete()
                    services.bump(interview)
        if by_interview:
            self.stdout.write(self.style.SUCCESS('  Removed (a new interview version was saved).') if fix
                              else '  Run again with --fix-drafts to remove them.')
        if sent_deals:
            self.stdout.write(self.style.WARNING(
                f'Already sent to a seller, not changed: {", ".join(sent_deals)}. Review these with the broker.'))
