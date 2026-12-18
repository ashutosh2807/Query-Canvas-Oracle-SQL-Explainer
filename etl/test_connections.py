import json
import os
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from organization.access import issue_assignment
from organization.models import Role, Section

from .connection_models import OracleConnection, OracleProbe
from .connection_service import claim_probe, connection_states, decrypt_password, process_probe, save_connection, schedule_probes
from .models import ProcedureCatalogSnapshot
from .oracle import OracleConfigurationError, OracleOperationError, oracle_profiles
from .services import publish


class OracleConnectionTests(TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {
            "ETL_ORACLE_PROFILES": "", "ETL_ORACLE_SECRET_KEY": "example-key-which-is-shared-by-web-and-worker",
        })
        environment.start()
        self.addCleanup(environment.stop)
        user_model = get_user_model()
        self.admin = user_model.objects.create_superuser("oracle-admin")
        self.member = user_model.objects.create_user("flow-member")
        self.manager = user_model.objects.create_user("flow-admin")
        issue_assignment(self.admin, section=Section.FLOW, role=Role.MEMBER, user=self.member)
        issue_assignment(self.admin, section=Section.FLOW, role=Role.ADMIN, user=self.manager)
        self.client.force_login(self.admin)

    def save(self, name="finance", **data):
        fields = {
            "action": "save", "name": name, "dsn": "db.internal:1521/REPORTING",
            "username": "ETL_USER", "password": "test-only-secret",
            "routines": "REPORTS.AS_XLSX.EXPORT_BOOK",
        }
        fields.update(data)
        return self.client.post(reverse("organization:oracle"), fields)

    def delete(self, name="finance", *, confirm=True):
        fields = {"action": "delete", "name": name}
        if confirm:
            fields["confirm"] = "1"
        return self.client.post(reverse("organization:oracle"), fields)

    def test_settings_save_encrypts_password_and_queues_nonblocking_probe(self):
        with patch("etl.connection_service.probe_oracle") as probe:
            result = self.save()
        self.assertEqual(result.status_code, 302)
        probe.assert_not_called()
        saved = OracleConnection.objects.get(pk="finance")
        self.assertNotIn("test-only-secret", saved.password_encrypted)
        self.assertEqual(connection_states()["finance"]["status"], "checking")
        self.assertNotIn("test-only-secret", self.client.get(reverse("organization:oracle")).content.decode())
        self.assertNotIn("test-only-secret", self.client.get(reverse("organization:oracle_status")).content.decode())

    def test_missing_cryptography_and_native_import_failure_have_different_instructions(self):
        import_module = __import__
        for error, message in (
            (ModuleNotFoundError("No module named 'cryptography'", name="cryptography"), "is missing cryptography"),
            (ImportError("DLL load failed"), "could not load cryptography"),
        ):
            with self.subTest(error=type(error).__name__):
                def import_library(name, *args, **kwargs):
                    if name == "cryptography.fernet":
                        raise error
                    return import_module(name, *args, **kwargs)

                with patch("builtins.__import__", side_effect=import_library), self.assertLogs(
                    "etl.connection_service", level="WARNING",
                ) as logs:
                    with self.assertRaisesMessage(OracleConfigurationError, message):
                        decrypt_password("unused-test-ciphertext")
                self.assertIn(str(error), logs.output[0])

    def test_worker_checks_authenticated_read_only_query_with_stored_password(self):
        self.assertEqual(self.save().status_code, 302)
        driver = MagicMock(Error=RuntimeError)
        cursor = driver.connect.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (1,)
        with patch("etl.oracle.import_module", return_value=driver):
            process_probe(claim_probe())
        self.assertEqual(driver.connect.call_args.kwargs["password"], "test-only-secret")
        self.assertEqual(cursor.execute.call_args.args, ("SELECT 1 FROM DUAL", {}))
        driver.connect.return_value.commit.assert_not_called()
        self.assertEqual(connection_states()["finance"]["status"], "live")
        self.assertIsNotNone(connection_states()["finance"]["checked_at"])
        self.assertEqual(oracle_profiles(include_status=True)["finance"]["status"], "live")

    def test_probe_reports_failure_and_worker_loss_expires_live_status(self):
        self.save()
        with patch("etl.connection_service.probe_oracle", side_effect=OracleOperationError("Oracle connection failed.")):
            process_probe(claim_probe())
        self.assertEqual(connection_states()["finance"]["status"], "offline")
        state = OracleProbe.objects.get(pk="finance")
        state.checked_at = timezone.now() - timedelta(minutes=4)
        state.save(update_fields=("checked_at",))
        self.assertEqual(connection_states()["finance"]["status"], "stale")

    def test_edit_invalidates_checks_without_revealing_or_replacing_blank_credentials(self):
        self.save()
        before = OracleConnection.objects.get(pk="finance")
        first = claim_probe()
        self.assertEqual(self.save(existing="finance", password="", routines="REPORTS.NEW_ROUTINE").status_code, 302)
        self.assertEqual(OracleConnection.objects.get(pk="finance").password_encrypted, before.password_encrypted)
        with patch("etl.connection_service.probe_oracle") as probe:
            process_probe(first)
        probe.assert_not_called()
        self.assertEqual(connection_states()["finance"]["status"], "checking")

    def test_probe_finished_after_credential_rotation_cannot_publish_stale_live_status(self):
        self.save()
        first = claim_probe()

        def rotate_while_checking(profile):
            response = self.save(existing="finance", password="new-password")
            self.assertEqual(response.status_code, 302)

        with patch("etl.connection_service.probe_oracle", side_effect=rotate_while_checking):
            process_probe(first)
        self.assertEqual(connection_states()["finance"]["status"], "checking")
        self.assertNotEqual(claim_probe().request_id, first.request_id)

    def test_connection_management_requires_flow_admin_access_and_csrf(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("organization:oracle")).status_code, 403)
        self.assertEqual(self.save().status_code, 403)
        self.assertEqual(self.delete().status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse("organization:oracle")).status_code, 200)
        checked = Client(enforce_csrf_checks=True)
        checked.force_login(self.manager)
        self.assertEqual(checked.post(reverse("organization:oracle"), {"action": "save"}).status_code, 403)
        self.assertEqual(checked.post(reverse("organization:oracle"), {"action": "delete", "confirm": "1"}).status_code, 403)

    def test_flow_admin_can_edit_and_delete_own_connection_after_confirmation(self):
        self.client.force_login(self.manager)
        name = "manager-reports"
        settings_page = reverse("organization:oracle")
        self.assertEqual(self.save(name).status_code, 302)
        self.assertEqual(OracleConnection.objects.get(pk=name).owner_id, self.manager.pk)
        self.assertEqual(self.client.get(settings_page, {"edit": name}).status_code, 200)
        updated = self.save(name, existing=name, dsn="new.internal:1521/REPORTS", username="REPORT_USER", password="updated-secret")
        self.assertEqual(updated.status_code, 302)
        profile = OracleConnection.objects.get(pk=name)
        self.assertEqual((profile.dsn, profile.username), ("new.internal:1521/REPORTS", "REPORT_USER"))
        self.assertEqual(decrypt_password(profile.password_encrypted), "updated-secret")
        self.assertEqual(connection_states()[name]["status"], "checking")

        for user in (self.manager, self.admin):
            ProcedureCatalogSnapshot.objects.create(
                user=user, profile=name, schema="TRREPS", configuration="test", loaded_at=timezone.now(), result={},
            )
        self.assertEqual(self.client.get(settings_page, {"delete": name}).status_code, 200)
        self.delete(name, confirm=False)
        self.assertTrue(OracleConnection.objects.filter(pk=name).exists())
        self.assertEqual(ProcedureCatalogSnapshot.objects.filter(profile=name).count(), 2)
        self.assertEqual(self.delete(name).status_code, 302)
        self.assertFalse(OracleConnection.objects.filter(pk=name).exists())
        self.assertFalse(OracleProbe.objects.filter(pk=name).exists())
        self.assertFalse(ProcedureCatalogSnapshot.objects.filter(profile=name).exists())

    def test_flow_admin_cannot_modify_or_delete_another_admins_connection(self):
        user = get_user_model().objects.create_user("other-flow-admin")
        issue_assignment(self.admin, section=Section.FLOW, role=Role.ADMIN, user=user)
        self.client.force_login(user)
        self.assertEqual(self.save().status_code, 302)
        original = OracleConnection.objects.get(pk="finance")

        self.client.force_login(self.manager)
        settings_page = reverse("organization:oracle")
        self.assertEqual(self.client.get(settings_page, {"edit": "finance"}).status_code, 403)
        self.assertEqual(self.client.get(settings_page, {"delete": "finance"}).status_code, 403)
        self.assertEqual(self.save(existing="finance", dsn="changed.internal:1521/REPORTS").status_code, 403)
        self.assertEqual(self.delete().status_code, 403)
        profile = OracleConnection.objects.get(pk="finance")
        self.assertEqual((profile.dsn, profile.password_encrypted, profile.owner_id),
                         (original.dsn, original.password_encrypted, user.pk))

    def test_super_admin_can_manage_a_flow_admins_connection_without_taking_ownership(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.save().status_code, 302)

        self.client.force_login(self.admin)
        self.assertEqual(self.save(existing="finance", password="", username="NEW_REPORT_USER").status_code, 302)
        profile = OracleConnection.objects.get(pk="finance")
        self.assertEqual((profile.username, profile.owner_id, profile.updated_by_id),
                         ("NEW_REPORT_USER", self.manager.pk, self.admin.pk))
        self.assertEqual(self.delete().status_code, 302)
        self.assertFalse(OracleConnection.objects.filter(pk="finance").exists())

    def test_existing_environment_profiles_are_preserved_and_require_first_manual_check(self):
        environment = {"legacy": {"dsn": "oracle-old", "user": "OLD", "password_env": "OLD_SECRET"}}
        with patch.dict(os.environ, {"ETL_ORACLE_PROFILES": json.dumps(environment)}):
            self.assertEqual(oracle_profiles(), {"legacy": {"test_available": False}})
            schedule_probes(timezone.now())
            self.assertIsNone(claim_probe())
            self.assertEqual(self.client.post(reverse("organization:oracle"), {"action": "check", "name": "legacy"}).status_code, 302)
            self.assertEqual(claim_probe().name, "legacy")
            self.assertEqual(self.save("legacy").status_code, 200)
            self.assertIn(self.client.get(reverse("organization:oracle"), {"edit": "legacy"}).status_code, (403, 404))
            self.delete("legacy")
            self.assertIn("legacy", oracle_profiles())
            self.assertTrue(OracleProbe.objects.filter(pk="legacy").exists())

    def test_later_environment_collision_cannot_silently_retarget_workflows(self):
        self.save()
        environment = {"FINANCE": {"dsn": "oracle-unrelated", "user": "OLD", "password_env": "OLD_SECRET"}}
        with patch.dict(os.environ, {"ETL_ORACLE_PROFILES": json.dumps(environment)}):
            with self.assertRaisesMessage(OracleConfigurationError, "both Settings and the server environment"):
                oracle_profiles()

    def test_settings_rejects_test_connection_reusing_production_credentials_and_dsn_injection(self):
        self.assertEqual(self.save().status_code, 302)
        response = self.save("finance-test", test_only="on")
        self.assertContains(response, "separate database or account")
        response = self.save("internal", dsn="(DESCRIPTION=(ADDRESS=(HOST=example)))")
        self.assertContains(response, "host:port/service")
        self.assertFalse(OracleConnection.objects.filter(pk__in=("finance-test", "internal")).exists())

    def test_unused_connection_address_and_account_can_be_corrected(self):
        self.assertEqual(self.save().status_code, 302)
        edit = self.save(existing="finance", dsn="fixed.internal:1521/REPORTING", username="FIXED_USER", password="")
        self.assertEqual(edit.status_code, 302)
        profile = OracleConnection.objects.get(pk="finance")
        self.assertEqual((profile.dsn, profile.username), ("fixed.internal:1521/REPORTING", "FIXED_USER"))

    def test_used_connection_target_is_pinned_to_workflow(self):
        self.assertEqual(self.save().status_code, 302)
        publish(self.admin, "Reporting workflow", "finance", {
            "steps": [{"id": "note", "kind": "note", "title": "Reporting"}],
        })
        self.assertEqual(self.save("finance", existing="finance", dsn="other.internal:1521/TEST", password="").status_code, 302)
        self.assertEqual(OracleConnection.objects.get(pk="finance").dsn, "db.internal:1521/REPORTING")
        self.delete()
        self.assertTrue(OracleConnection.objects.filter(pk="finance").exists())

    def test_active_transfer_and_saved_workflow_protect_a_connection_from_deletion(self):
        from data_desk.models import JobStatus, SavedWorkflow, TransferJob, TransferKind

        self.assertEqual(self.save().status_code, 302)
        connection_page = reverse("organization:oracle")
        job = TransferJob.objects.create(owner=self.admin, name="Report", profile="finance", kind=TransferKind.EXPORT, config={})
        self.assertContains(self.client.get(connection_page, {"delete": "finance"}), "queued or running jobs")
        self.delete()
        self.assertTrue(OracleConnection.objects.filter(pk="finance").exists())

        job.status = JobStatus.SUCCEEDED
        job.save(update_fields=("status",))
        workflow = SavedWorkflow.objects.create(owner=self.admin, name="Report settings", profile="finance", kind=TransferKind.EXPORT, config={})
        self.assertContains(self.client.get(connection_page, {"delete": "finance"}), "saved Data Desk workflow")
        self.delete()
        self.assertTrue(OracleConnection.objects.filter(pk="finance").exists())

        workflow.delete()
        self.assertEqual(self.delete().status_code, 302)
        self.assertFalse(OracleConnection.objects.filter(pk="finance").exists())
        self.assertTrue(TransferJob.objects.filter(pk=job.pk).exists())

    def test_legacy_connection_can_be_managed_by_a_super_admin(self):
        self.assertEqual(self.save().status_code, 302)
        OracleConnection.objects.filter(pk="finance").update(owner=None, updated_by=self.manager)
        self.client.force_login(self.manager)
        self.assertEqual(self.save(existing="finance", password="updated-secret").status_code, 403)
        self.assertEqual(self.delete().status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("organization:oracle"), {"edit": "finance"}).status_code, 200)
        self.assertEqual(self.delete().status_code, 302)
        self.assertFalse(OracleConnection.objects.filter(pk="finance").exists())

    def test_linked_test_connection_target_cannot_change_at_save(self):
        saved_test = self.save("finance-test", dsn="sandbox.internal:1521/REPORTS", test_only="on")
        self.assertEqual(saved_test.status_code, 302)
        self.assertEqual(self.save(test_profile="finance-test").status_code, 302)
        sandbox = OracleConnection.objects.get(pk="finance-test")
        with self.assertRaisesMessage(OracleConfigurationError, "referenced by a workflow or test link"):
            save_connection(self.admin, {
                "dsn": "unrelated.internal:1521/REPORTS", "username": sandbox.username, "test_only": True,
                "password": "", "routines": [], "test_profile": "",
            }, existing=sandbox)
