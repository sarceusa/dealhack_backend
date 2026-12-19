"""OPS-03 / OPS-04 / OPS-06 / OPS-07: the supervisor/QA checks, the software developer agent and approval deployment.

The daily QA run stores its checks; repeated failures become one incident; the developer agent (an AI call marked as
development) writes a diagnosis and candidate patch as an owner-approved change proposal and emails the owner; it
never edits code. An approved proposal with a reviewed commit is deployed through the GitHub Actions workflow, verified
afterwards, and can be rolled back. Loop guards: one diagnosis per incident a day and a daily cost cap."""
import io
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from operations import qa_agent
from operations.ai import MockProvider
from operations.models import AiCall, AiModel, ChangeProposal, EmailMessage, Incident, Job, QaRun

from .testing import PASSWORD, ApiTestBase

TRACE = ('ValueError: invalid literal for int() with base 10: \'abc\'\n'
         'Traceback (most recent call last):\n  File "{path}", line {line}, in run\n    total = int(value)\n')


class OpsAgentTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_in('owner@example.com')
        from django.conf import settings
        self.source = f'{settings.BASE_DIR}/operations/reports.py'
        with open(self.source, encoding='utf-8') as f:
            self.line = next(i for i, l in enumerate(f, start=1) if l.startswith('def figures'))

    def failed(self, kind='cim_render', error=None, n=0):
        return Job.objects.create(kind=kind, status='failed', idempotency_key=f'fail-{kind}-{n}-{Job.objects.count()}',
                                  error=error or TRACE.format(path=self.source, line=self.line).replace('abc', f'abc{n}'))

    def test_repeated_failures_become_one_incident_counted_once(self):
        self.failed(n=1)
        self.failed(n=2)
        qa_agent.collect_incidents()
        qa_agent.collect_incidents()  # the same jobs are not counted again
        incident = Incident.objects.get()
        self.assertEqual((incident.kind, incident.occurrences, incident.status), ('cim_render', 2, 'open'))

    def test_the_developer_agent_proposes_a_fix_and_emails_the_owner_but_never_edits_code(self):
        prompts = []
        real = MockProvider.complete

        def spy(provider, model, system, prompt, task_type, images=None):
            if task_type == 'dev_diagnosis':
                prompts.append(prompt)
            return real(provider, model, system, prompt, task_type, images)

        self.failed(n=1)
        qa_agent.collect_incidents()
        with mock.patch.object(MockProvider, 'complete', spy):
            proposal = qa_agent.diagnose(Incident.objects.get())
        self.assertEqual((proposal.scope, proposal.status), ('platform', 'proposed'))
        self.assertIn('Likely cause', proposal.description)
        self.assertIn('def figures', prompts[0])  # the source lines named in the traceback were read
        self.assertTrue(AiCall.objects.filter(task_type='dev_diagnosis', is_development=True).exists())
        self.assertTrue(EmailMessage.objects.filter(kind='dev_proposal', recipients=['owner@example.com']).exists())
        self.assertEqual(Incident.objects.get().status, 'proposed')

    def test_loop_guards_one_diagnosis_a_day_and_a_cost_cap(self):
        self.failed(n=1)
        qa_agent.collect_incidents()
        incident = Incident.objects.get()
        self.assertIsNotNone(qa_agent.diagnose(incident))
        incident.refresh_from_db()
        self.assertIsNone(qa_agent.diagnose(incident))  # again today: skipped
        self.failed(kind='listing_write', n=9)
        qa_agent.collect_incidents()
        second = Incident.objects.get(kind='listing_write')
        model = AiModel.objects.create(provider='test', name='dev', tier='economy', allows_confidential=True)
        AiCall.objects.create(model=model, agent='developer', task_type='dev_diagnosis', cost_usd=Decimal('5'),
                              succeeded=True, routing_reason='test', is_development=True)
        with override_settings(DEV_AGENT_DAILY_USD=1):
            self.assertIsNone(qa_agent.diagnose(second))
        self.assertEqual(ChangeProposal.objects.filter(scope='platform').count(), 1)

    def test_the_daily_run_happens_once_a_day(self):
        with mock.patch.object(qa_agent, 'smoke_checks', return_value=[]):
            qa_agent.run_daily()
            qa_agent.run_daily()
        self.assertEqual(QaRun.objects.filter(trigger='daily').count(), 1)
        data = self.client.get('/api/owner/qa').json()
        self.assertEqual(len(data['runs']), 1)
        self.assertIn('checks', data['runs'][0])

    def proposal(self, **extra):
        fields = {'title': 'Fix render', 'description': 'x', 'scope': 'platform', 'status': 'approved',
                  'decided_by': self.owner, 'decided_at': timezone.now(), **extra}
        return ChangeProposal.objects.create(**fields)

    def test_deploy_needs_approval_a_commit_and_the_tokens(self):
        p = ChangeProposal.objects.create(title='Fix', description='x', scope='platform')
        url = f'/api/owner/proposals/{p.id}/deploy'
        self.assertEqual(self.send('post', url, {'commitSha': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'}).status_code, 409)  # not approved
        p = self.proposal()
        url = f'/api/owner/proposals/{p.id}/deploy'
        self.assertEqual(self.send('post', url, {'commitSha': 'not a sha'}).status_code, 400)
        refused = self.send('post', url, {'commitSha': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'})
        self.assertEqual(refused.status_code, 409)
        self.assertIn('GITHUB_DEPLOY_TOKEN', refused.json()['error'])

    @override_settings(GITHUB_DEPLOY_TOKEN='gh-test', GITHUB_REPO='acme/dealhack', RELEASE_SHA='1111111111111111111111111111111111111111')
    def test_deploy_runs_the_workflow_and_rollback_redeploys_the_previous_commit(self):
        sent = []

        def github(request, timeout=None):
            sent.append((request.full_url, json.loads(request.data), request.get_header('Authorization')))
            return io.BytesIO(b'')

        p = self.proposal()
        with mock.patch('operations.qa_agent.urllib.request.urlopen', github):
            response = self.send('post', f'/api/owner/proposals/{p.id}/deploy', {'commitSha': 'abcdef1234abcdef1234abcdef1234abcdef1234'})
            self.assertEqual(response.status_code, 200, response.content)
            p.refresh_from_db()
            self.assertEqual((p.status, p.commit_sha, p.payload['previousSha']), ('deployed', 'abcdef1234abcdef1234abcdef1234abcdef1234', '1111111111111111111111111111111111111111'))
            back = self.send('post', f'/api/owner/proposals/{p.id}/rollback')
            self.assertEqual(back.status_code, 200, back.content)
        url, body, auth = sent[0]
        self.assertTrue(url.endswith('/repos/acme/dealhack/actions/workflows/deploy.yml/dispatches'))
        self.assertEqual((body['inputs']['sha'], auth), ('abcdef1234abcdef1234abcdef1234abcdef1234', 'Bearer gh-test'))
        self.assertEqual(sent[1][1]['inputs']['sha'], '1111111111111111111111111111111111111111')
        p.refresh_from_db()
        self.assertEqual(p.status, 'rolled_back')

    def test_a_deployed_change_is_verified_by_a_health_run(self):
        p = self.proposal(commit_sha='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', status='deployed',
                          payload={'verifyAfter': (timezone.now() - timedelta(minutes=1)).isoformat()})
        ChangeProposal.objects.filter(id=p.id).update(status='deployed')
        with mock.patch.object(qa_agent, 'smoke_checks', return_value=[]):
            qa_agent.verify_deployments()
        p.refresh_from_db()
        self.assertIn(p.payload['verification']['state'], ('ok', 'warn', 'error'))
        self.assertTrue(QaRun.objects.filter(trigger='deploy').exists())

    def test_only_the_owner(self):
        self.sign_out()
        self.sign_in('admin@example.com')
        self.assertEqual(self.client.get('/api/owner/qa').status_code, 403)
        p = self.proposal()
        self.assertEqual(self.send('post', f'/api/owner/proposals/{p.id}/deploy', {'commitSha': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'}).status_code, 403)
