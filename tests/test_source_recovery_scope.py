import unittest

from skilldash.routes.scan import _source_recovery_actionability
from skilldash.routes.skill import _dashboard_managed_update_dir


class TestSourceRecoveryScope(unittest.TestCase):
    def test_agent_user_root_is_actionable(self):
        actionable, reason = _source_recovery_actionability({
            "category": "user", "layer": "active-root", "policy": "manage",
        })
        self.assertTrue(actionable)
        self.assertEqual("agent-user-root", reason)

    def test_project_collection_is_directory_managed(self):
        actionable, reason = _source_recovery_actionability({
            "category": "project", "layer": "project-local", "policy": "review",
        })
        self.assertFalse(actionable)
        self.assertEqual("directory-managed", reason)

    def test_symlink_farm_is_not_actionable(self):
        actionable, reason = _source_recovery_actionability({
            "category": "user", "layer": "active-root", "policy": "manage",
            "is_symlink_farm": True,
        })
        self.assertFalse(actionable)
        self.assertEqual("symlink-farm", reason)

    def test_host_managed_user_root_is_not_actionable(self):
        actionable, reason = _source_recovery_actionability({
            "category": "user", "layer": "active-root", "policy": "manage",
            "runtime_state": "user-root", "package_role": "buddy-user-root",
        })
        self.assertFalse(actionable)
        self.assertEqual("host-managed", reason)


class TestBatchUpdateScope(unittest.TestCase):
    def test_user_and_project_dirs_are_managed(self):
        self.assertTrue(_dashboard_managed_update_dir({
            "category": "user", "layer": "active-root",
        }))
        self.assertTrue(_dashboard_managed_update_dir({
            "category": "project", "layer": "project-local",
        }))

    def test_host_and_vendor_dirs_are_read_only(self):
        self.assertFalse(_dashboard_managed_update_dir({
            "category": "user", "layer": "active-root",
            "package_role": "buddy-user-root",
        }))
        self.assertFalse(_dashboard_managed_update_dir({
            "category": "marketplace", "layer": "vendor-bundled",
        }))


if __name__ == "__main__":
    unittest.main()
