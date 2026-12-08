"""Dependency-free path setting tests (no DB, model or external calls)."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from starter import v7_team_paths as p


class Paths(unittest.TestCase):
    def test_unset_preserves_paths(self):
        with patch.dict(os.environ,{},clear=True):
            a=SimpleNamespace(documents=Path("/tmp/local.jsonl"),model_dir=None,
                              gb_artifact=p.AUDIT/"models/gb.bin")
            p.configure_paths(a,relation=True)
            self.assertEqual(a.documents,Path("/tmp/local.jsonl"))
            self.assertIsNone(a.model_dir)
            self.assertEqual(a.gb_artifact,p.AUDIT/"models/gb.bin")

    def test_explicit_operator_paths(self):
        with patch.dict(os.environ,{"AEGIS_V7_DOCUMENTS":"/srv/private/docs.jsonl",
                                    "AEGIS_V7_MODEL_DIR":"/srv/models/v7",
                                    "AEGIS_V7_GB_ARTIFACT":str(p.AUDIT/"gb.bin")},clear=True):
            a=SimpleNamespace(documents=None,model_dir=None,gb_artifact=None)
            self.assertIs(p.configure_paths(a,relation=True),a)
            self.assertEqual(a.documents,Path("/srv/private/docs.jsonl"))
            self.assertEqual(a.model_dir,Path("/srv/models/v7"))
            self.assertEqual(a.gb_artifact,p.AUDIT/"gb.bin")

    def test_reject_relative_and_outside_protected_root(self):
        with patch.dict(os.environ,{"AEGIS_V7_MODEL_DIR":"relative"},clear=True):
            with self.assertRaisesRegex(RuntimeError,"V7_ASSET_ABSOLUTE_PATH"):
                p.configure_paths(SimpleNamespace(model_dir=None))
        with patch.dict(os.environ,{"AEGIS_V7_GB_ARTIFACT":"/tmp/gb.bin"},clear=True):
            with self.assertRaisesRegex(RuntimeError,"V7_ASSET_OUTSIDE_PROTECTED_ROOT"):
                p.configure_paths(SimpleNamespace(gb_artifact=None),relation=True)


if __name__=="__main__":
    unittest.main()
