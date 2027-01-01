import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from vacuula_server import entrypoint


class DropPrivilegesTest(unittest.TestCase):
    def test_non_root_is_noop(self):
        with mock.patch.object(os, "geteuid", return_value=10001), \
                mock.patch.object(os, "setuid") as setuid:
            entrypoint.drop_privileges()
            setuid.assert_not_called()

    def test_root_drops_to_puid_pgid_and_chowns(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            (data / "ssl").mkdir(parents=True)
            (data / "vacuula.db").touch()
            with mock.patch.object(os, "geteuid", return_value=0), \
                    mock.patch.object(entrypoint, "_data_dir", return_value=data), \
                    mock.patch.object(os, "lchown") as lchown, \
                    mock.patch.object(os, "setgroups") as setgroups, \
                    mock.patch.object(os, "setgid") as setgid, \
                    mock.patch.object(os, "setuid") as setuid, \
                    mock.patch.dict(os.environ, {"PUID": "1234", "PGID": "1235"}):
                entrypoint.drop_privileges()
            setgroups.assert_called_once_with([])
            setgid.assert_called_once_with(1235)
            setuid.assert_called_once_with(1234)
            chowned = {call.args[0] for call in lchown.call_args_list}
            self.assertTrue(any(p.endswith("vacuula.db") for p in chowned))

    def test_puid_zero_keeps_root(self):
        with mock.patch.object(os, "geteuid", return_value=0), \
                mock.patch.object(os, "setuid") as setuid, \
                mock.patch.dict(os.environ, {"PUID": "0"}):
            entrypoint.drop_privileges()
            setuid.assert_not_called()


if __name__ == "__main__":
    unittest.main()
