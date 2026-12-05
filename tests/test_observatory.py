import json
import tempfile
from io import BytesIO
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from chain import BatchOutspends, CoreUTXO, double_sha, scan_block
from monitor import Store
from server import REGISTRY, outputs

HERE = Path(__file__).parent
SPENDER = 'f4184fc596403b9d638783cf57adfe4c75c605f6356fbc91338530e9831e9e16'


class RegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.store = Store(REGISTRY, Path(cls.directory.name) / 'chain.db')

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_registry_and_attribution_overlap(self):
        with closing(self.store.connect()) as db:
            overview = self.store.overview(db)
            self.assertEqual(overview['totals']['outputs'], 21954)
            self.assertEqual(overview['totals']['issuedSats'], 109770249000000)
            self.assertEqual(overview['totals']['unspendable'], 1)
            self.assertEqual(sum(sum(m['days']) for m in overview['months']), 21954)
            finney = outputs(db, {'q':['#9']})['records'][0]
            self.assertTrue(finney['patoshi'])
            self.assertEqual(finney['attribution'], 'historical')
            self.assertEqual(finney['spendTxid'], SPENDER)
            self.assertEqual(outputs(db, {'q':[finney['address']]})['total'], 1)
            self.assertEqual(outputs(db, {'q':['%']})['total'], 0)

    def test_batched_explorer_requires_valid_entries_for_every_reward(self):
        rows = [{"txid": "a"*64, "height": 3, "vout": 0}, {"txid": "b"*64, "height": 9, "vout": 0}]
        with patch("chain.fetch", side_effect=["anchor", [[{"spent": False}], [{"spent": True}]], [[]]]):
            verifier = BatchOutspends("https://example.invalid", {"height": 100000, "hash": "anchor"})
            self.assertEqual(verifier.unspent_heights(rows), {3})
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                verifier.unspent_heights(rows)

    def test_core_requires_exact_script_and_ignores_unconfirmed_spends(self):
        with closing(self.store.connect()) as db:
            rows = db.execute('SELECT * FROM outputs WHERE height IN (3,9) ORDER BY height').fetchall()
        anchor = {'height': 100000, 'hash': '11' * 32}
        coin = {'bestblock': anchor['hash'], 'confirmations': 99998, 'coinbase': True,
                'value': 50, 'scriptPubKey': {'hex': '41' + rows[0]['pubkey'] + 'ac'}}
        def rpc(request, timeout):
            calls = json.loads(request.data)
            self.assertEqual(calls[0]['params'], [anchor['height']])
            self.assertEqual(calls[1]['params'], [rows[0]['txid'], 0, False])
            body = [{'id': 9, 'result': None}, {'id': -1, 'result': anchor['hash']}, {'id': 3, 'result': coin}]
            return BytesIO(json.dumps(body).encode())
        with patch('chain.urllib.request.urlopen', side_effect=rpc):
            verifier = CoreUTXO('https://example.invalid', anchor)
            self.assertEqual(verifier.unspent_heights(rows), {3})
            coin['scriptPubKey']['hex'] = '51'
            with self.assertRaisesRegex(ValueError, 'does not match'):
                verifier.unspent_heights(rows)

    def test_parse_real_block_170(self):
        raw = bytes.fromhex((HERE / 'block170.hex').read_text())
        h = double_sha(raw[:80])[::-1].hex()
        parent = raw[4:36][::-1].hex()
        self.assertEqual(scan_block(raw, h, parent, self.store.watched)[1], [(SPENDER, 9)])
        with self.assertRaises(ValueError):
            scan_block(raw[:-1], h, parent, self.store.watched)

    def test_segwit_txid_excludes_witness_and_detects_bad_tree(self):
        outpoint = b'X' * 32 + bytes(4)
        version, lock = bytes.fromhex('02000000'), bytes(4)
        core = b'\x01' + outpoint + b'\x00' + bytes.fromhex('ffffffff') + b'\x01' + bytes(8) + b'\x00'
        tx = version + b'\x00\x01' + core + b'\x01\x02ab' + lock
        txid = double_sha(version + core + lock)
        header = bytes(36) + txid + bytes(12)
        raw = header + b'\x01' + tx
        self.assertEqual(scan_block(raw, double_sha(header)[::-1].hex(), '00'*32, {outpoint:42})[1],
                         [(txid[::-1].hex(), 42)])
        with self.assertRaisesRegex(ValueError, "Merkle|tree"):
            scan_block(raw[:-1] + b'\x01', double_sha(header)[::-1].hex(), '00'*32, {})


class ReorgTest(unittest.TestCase):
    def test_orphaned_spend_is_rechecked_and_checkpoint_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(REGISTRY, Path(tmp) / 'chain.db')
            with closing(store.connect()) as db, db:
                db.executemany('INSERT INTO blocks VALUES (?,?,0)', [(100000, 'parent'), (100001, 'orphan')])
                db.execute("UPDATE outputs SET status='spent',spendTxid='orphan-tx',spendHeight=100001 WHERE height=3")
            latest = [{'id':'replacement','height':100001,'timestamp':42},{'id':'parent','height':100000}]
            with patch('monitor.fetch', side_effect=[latest,b'raw']), patch('monitor.scan_block', return_value=(42,[])):
                self.assertFalse(store.sync('test'))
            restarted = Store(REGISTRY, Path(tmp) / 'chain.db')
            with closing(restarted.connect()) as db:
                row = outputs(db, {'q':['3']})['records'][0]
                self.assertEqual(row['status'], 'unknown')
                self.assertIsNone(row['spendTxid'])
                self.assertEqual(restarted.overview(db)['network']['tipHash'], 'replacement')

    def test_bootstrap_cannot_overwrite_newer_spend_or_commit_detached_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(REGISTRY, Path(tmp) / 'chain.db')
            with closing(store.connect()) as db, db:
                row = db.execute('SELECT * FROM outputs WHERE height=3').fetchone()
                db.execute("INSERT INTO blocks VALUES (100000,'replacement',0)")
                db.commit()
                class Peer:
                    def unspent_heights(self, rows):
                        return {3}
                store.bootstrap_rows(db,[row],Peer(),'test',{'height':100000,'hash':'orphan'})
                self.assertEqual(db.execute('SELECT status FROM outputs WHERE height=3').fetchone()[0], 'unknown')
                db.execute("UPDATE outputs SET status='spent' WHERE height=3")
                db.commit()
                store.bootstrap_rows(db,[row],Peer(),'test',{'height':100000,'hash':'replacement'})
                self.assertEqual(db.execute('SELECT status FROM outputs WHERE height=3').fetchone()[0], 'spent')


if __name__ == '__main__':
    unittest.main()
