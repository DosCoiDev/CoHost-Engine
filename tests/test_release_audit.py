from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
from tools.release_audit import scan,apply_reviews,candidate_files

class ReleaseAuditTests(TestCase):
    def test_unknown_credential_pattern_is_a_blocker_without_printing_value(self):
        value='sk-'+'only_a_generated_test_fixture_'*2
        report=apply_reviews(scan([('example.py',value.encode())]),[])
        self.assertGreater(report['blocking_count'],0)
        self.assertNotIn(value,str(report))

    def test_review_is_bound_to_exact_line_hash_and_changed_line_is_blocked(self):
        value='sk-'+'only_a_generated_test_fixture_'*2
        report=scan([('tests/synthetic.py',value.encode())]);finding=report['findings'][0]
        review={**finding,'reason':'Explicit generated test fixture, not a credential'}
        self.assertEqual(apply_reviews(report,[review])['blocking_count'],0)
        changed=scan([('tests/synthetic.py',(value+'new').encode())])
        self.assertGreater(apply_reviews(changed,[review])['blocking_count'],0)

    def test_actual_environment_value_cannot_be_reviewed_away(self):
        with patch.dict('os.environ',{'OPENAI_API_KEY':'generated-mock-value-never-real'}):
            report=scan([('x.txt',b'generated-mock-value-never-real')])
        review=[{**f,'reason':'Invalid attempted review'} for f in report['findings']]
        self.assertGreater(apply_reviews(report,review)['blocking_count'],0)

    def test_candidate_walk_prunes_runtime_and_environments(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ('runtime/x.txt','.venv/x.txt','source.py','config.json','.env','.env.example'):
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('')
            self.assertEqual({name for name,data in candidate_files(root)},{'source.py','.env.example'})
