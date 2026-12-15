"""Offline contract checks. No credentials or network required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
EQUITY = (ROOT / "engine/reader.py").exists()
if EQUITY:
    from engine import reader, usage_ledger as ledger
else:
    sys.path.insert(0, str(ROOT / "pilot/anchored"))
    import reader
    import usage_ledger as ledger


class Accounting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, RUNNER_TEMP=tmp.name,
                         READING_LEDGER="equity" if EQUITY else "bond")
        env.start()
        self.addCleanup(env.stop)
        self.fake = MagicMock()
        modules = patch.dict(sys.modules, openai=self.fake)
        modules.start()
        self.addCleanup(modules.stop)
        self.call = self.fake.OpenAI.return_value.__enter__.return_value.chat.completions.create
        self.msg = NS(content='{}', refusal=None)
        self.choice = NS(message=self.msg, finish_reason='stop')
        self.call.return_value = NS(id='private-id', model='gpt-6.3-astra',
            choices=[self.choice], usage=NS(model_dump=lambda: dict(
                prompt_tokens=15164, completion_tokens=1520,
                prompt_tokens_details=dict(cached_tokens=0, cache_write_tokens=15161),
                completion_tokens_details=dict(reasoning_tokens=25))))

    def ask(self, schema=None):
        args = ('stage2', 'private-prompt', {'report':{'title':'secret'},'paragraphs':[
            {'page':1, 'text':'private-text'}]}, schema or {'type':'object'})
        if EQUITY:
            return reader.ask_openai('gpt-6.3-astra', 'high', *args)
        return reader.ask('gpt-6.3-astra', *args)

    def rows(self):
        return [json.loads(s) for s in ledger.ledger_path().read_text().splitlines()]

    def test_billing_and_privacy(self):
        result = self.ask()
        row, = self.rows()
        self.assertEqual(row['estimated_usd'], 0.212434)
        self.assertEqual(row['reasoning'], 25)
        self.assertEqual(row['status'], 'ok')
        for key in ['private-text', 'private-prompt', 'private-id', 'secret']:
            self.assertNotIn(key, str(row))
        os.environ.pop('READING_LEDGER')
        self.assertEqual(result, self.ask())
        self.assertEqual(len(self.rows()), 1)

    def test_timeout_is_unknown(self):
        self.call.side_effect = TimeoutError('private-error')
        with self.assertRaises(TimeoutError):
            self.ask()
        row, = self.rows()
        self.assertIsNone(row['estimated_usd'])
        self.assertNotIn('private-error', str(row))

    def test_incomplete_and_schema(self):
        self.choice.finish_reason = 'length'
        with self.assertRaises(ValueError):
            self.ask()
        self.choice.finish_reason = 'stop'
        self.ask({'type':'array'})
        a, b = self.rows()
        self.assertEqual([a['status'], b['status']], ['incomplete','schema_error'])
        self.assertEqual(ledger.summarize([a,b])['known_usd'], 0.424868)

    def test_replay_does_not_charge(self):
        db = reader.open_cache(Path(os.environ['RUNNER_TEMP'])/'test.db')
        self.addCleanup(db.close)
        args = ['gpt-6.3-astra'] + (['high'] if EQUITY else [])
        args += ['stage2','test',{}, {'type':'object'}]
        invoke = reader.ask_openai if EQUITY else reader.ask
        first = reader.cached_call(db,*args,False,invoke)
        self.assertEqual(first, reader.cached_call(db,*args,True,invoke))
        self.assertEqual(len(self.rows()),1)
        self.assertEqual(self.call.call_count,1)

    def test_private_upload(self):
        files = MagicMock()
        f = files.create.return_value.execute
        f.return_value = dict(ownedByMe=True,shared=True,id='x')
        with self.assertRaises(RuntimeError):
            ledger.upload(files,'test',{},MagicMock())
        files.update.assert_not_called()
        f.return_value['shared'] = False
        files.update.return_value.execute.return_value = dict(
            shared=False,ownedByMe=True,md5Checksum='99914b932bd37a50b983c5e7c90ae93b')
        ledger.upload(files,'test',{},MagicMock())
        files.update.assert_called_once()

    def test_monthly_dedup_and_unknown(self):
        self.ask()
        row, = self.rows()
        p = ledger.ledger_path().with_suffix('.json')
        p.write_text(json.dumps({'rows':[row]}))
        self.assertEqual(ledger.monthly([p,p])[0]['requests'],1)
        for updates in [dict(model='unknown'),dict(written=None),dict(tier='priority'),dict(cached=100)]:
            self.assertIsNone(ledger.cost(dict(row,**updates)))

    def test_disk_failure_is_nonblocking(self):
        with patch.object(ledger,'append',side_effect=OSError):
            self.assertEqual(self.ask()[0],{})

    @unittest.skipUnless(EQUITY, 'equity weekly only')
    def test_weekly(self):
        self.msg.content=json.dumps(dict(executive_clash_summary='x',core_vs_all_divergence_note='y',
                                        verified_shifts=[],emergent_narratives=[]))
        reader.synthesize_weekly({'week':'2026-12-14'})
        self.assertEqual(self.rows()[0]['week'],'2026-12-14')


if __name__ == "__main__":
    unittest.main()
