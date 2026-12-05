import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from chain import double_sha, scan_block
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
