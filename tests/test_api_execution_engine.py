# Copyright 2026 Google LLC and contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#            http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for api_execution_engine.py."""

import unittest
from unittest.mock import MagicMock, patch, mock_open

from custom_image_utils.api_execution_engine import ApiExecutionEngine, BuildState


class TestApiExecutionEngine(unittest.TestCase):
    def setUp(self):
        self.auth_patch = patch(
            "google.auth.default", return_value=(None, "test-project")
        )
        self.auth_patch.start()
        self.addCleanup(self.auth_patch.stop)

        self.images_patch = patch("google.cloud.compute_v1.ImagesClient")
        self.images_patch.start()
        self.addCleanup(self.images_patch.stop)

        self.disks_patch = patch("google.cloud.compute_v1.DisksClient")
        self.disks_patch.start()
        self.addCleanup(self.disks_patch.stop)

        self.instances_patch = patch("google.cloud.compute_v1.InstancesClient")
        self.instances_patch.start()
        self.addCleanup(self.instances_patch.stop)

        self.storage_patch = patch("google.cloud.storage.Client")
        self.storage_patch.start()
        self.addCleanup(self.storage_patch.stop)

        self.engine = ApiExecutionEngine()
        self.engine.compute_helper = MagicMock()

    def test_get_default_project(self):
        with patch("google.auth.default", return_value=(None, "test-project")):
            project_id = self.engine._get_default_project()
            self.assertEqual(project_id, "test-project")

    def test_get_default_project_with_credentials(self):
        mock_creds = MagicMock()
        mock_creds.project_id = "credentials-project"
        self.engine.credentials = mock_creds
        try:
            project_id = self.engine._get_default_project()
            self.assertEqual(project_id, "credentials-project")
        finally:
            self.engine.credentials = None

    def test_get_default_project_missing(self):
        with patch("google.auth.default", return_value=(None, None)):
            with self.assertRaises(RuntimeError):
                self.engine._get_default_project()

    def test_infer_args_with_project_and_base_image(self):
        args = MagicMock()
        args.project_id = "test-project"
        args.base_image_uri = (
            "projects/cloud-dataproc/global/images/dataproc-2-1-deb11-20260611"
        )
        args.base_image_family = None
        args.dataproc_version = None
        args.oauth = None
        args.network = None
        args.subnetwork = None
        args.zone = "us-central1-a"
        args.shutdown_instance_timer_sec = 300

        mock_image = MagicMock()
        mock_image.labels = {"goog-dataproc-version": "2.1.115-debian11"}
        self.engine.images_client.get.return_value = mock_image

        self.engine.infer_args(args)

        self.assertEqual(
            args.dataproc_base_image,
            "projects/cloud-dataproc/global/images/dataproc-2-1-deb11-20260611",
        )
        self.assertEqual(args.dataproc_version, "2.1.115-debian11")
        self.assertEqual(args.network, "projects/test-project/global/networks/default")

    def _infer_args(self, **overrides):
        args = MagicMock()
        args.project_id = "test-project"
        args.base_image_uri = None
        args.base_image_family = None
        args.dataproc_version = None
        args.oauth = None
        args.network = None
        args.subnetwork = None
        args.zone = "us-central1-a"
        args.shutdown_instance_timer_sec = 300
        for k, v in overrides.items():
            setattr(args, k, v)
        return args

    def test_infer_args_version_skips_unlabelled_images(self):
        unlabelled = MagicMock(labels=None, creation_timestamp="2026-01-01")
        unlabelled.name = "dataproc-2-1-deb11-unlabelled"
        labelled = MagicMock(
            labels={"goog-dataproc-version": "2-1-115-debian11"},
            creation_timestamp="2026-01-02",
        )
        labelled.name = "dataproc-2-1-deb11-20260611"
        self.engine.images_client.list.return_value = [unlabelled, labelled]

        args = self._infer_args(dataproc_version="2.1.115-debian11")
        self.engine.infer_args(args)

        self.assertEqual(
            args.dataproc_base_image,
            "projects/cloud-dataproc/global/images/dataproc-2-1-deb11-20260611",
        )

    def test_infer_args_family_with_unlabelled_image(self):
        self.engine.images_client.get_from_family.return_value = MagicMock(labels=None)
        args = self._infer_args(
            base_image_family="projects/p/global/images/family/my-family"
        )
        self.engine.infer_args(args)
        self.assertEqual(args.dataproc_version, "")

    def test_perform_sanity_checks_not_found(self):
        from google.api_core.exceptions import NotFound

        args = MagicMock()
        args.project_id = "test-project"
        args.image_name = "test-image"
        args.zone = "us-central1-a"

        self.engine.images_client.get.side_effect = NotFound("Not Found")
        self.engine.disks_client.get.side_effect = NotFound("Not Found")
        self.engine.instances_client.get.side_effect = NotFound("Not Found")
        # Should not raise exception
        self.engine.perform_sanity_checks(args)

    def test_perform_sanity_checks_already_exists(self):
        args = MagicMock()
        args.project_id = "test-project"
        args.image_name = "test-image"
        args.zone = "us-central1-a"

        self.engine.images_client.get.return_value = MagicMock()
        with self.assertRaises(RuntimeError) as ctx:
            self.engine.perform_sanity_checks(args)
        self.assertIn("already exists", str(ctx.exception))

    @patch("builtins.open", new_callable=mock_open, read_data="echo test")
    @patch("os.makedirs")
    @patch("time.sleep")
    def test_create_image_dry_run(self, mock_sleep, mock_makedirs, mock_open):
        args = MagicMock()
        args.dry_run = True

        # Should exit early without making any API calls
        self.engine.create_image(args)
        self.engine.images_client.insert.assert_not_called()

    def test_create_disk_success(self):
        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        args.dataproc_base_image = "projects/cloud-dataproc/global/images/dataproc-2-1"
        args.disk_size = 50

        self.engine.disks_client.insert.return_value = MagicMock(name="op")
        self.engine._create_disk(
            args, "test-disk", args.dataproc_base_image, BuildState()
        )
        self.engine.disks_client.insert.assert_called_once()

    def test_create_disk_failure(self):
        from google.api_core.exceptions import GoogleAPIError

        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        args.dataproc_base_image = "projects/cloud-dataproc/global/images/dataproc-2-1"
        args.disk_size = 50

        self.engine.disks_client.insert.side_effect = GoogleAPIError("GCP error")
        with self.assertRaises(RuntimeError) as ctx:
            self.engine._create_disk(
                args, "test-disk", args.dataproc_base_image, BuildState()
            )
        self.assertIn("Error creating boot disk", str(ctx.exception))

    @patch("builtins.open", new_callable=mock_open, read_data="echo startup")
    def test_create_vm_success(self, mock_open):
        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        args.machine_type = "n1-standard-4"
        args.service_account = "test-sa@project.iam.gserviceaccount.com"
        args.subnetwork = None
        args.network = "global/networks/default"
        args.no_external_ip = False
        args.accelerator = None
        args.metadata = "key1=value1"
        args.universe_domain = "googleapis.com"
        args.dataproc_version = "2.1.115"
        args.custom_sources_path = "gs://test-bucket/sources"
        args.shutdown_timer_in_sec = 300
        args.optional_components = None
        args.trusted_cert = ""

        self.engine.instances_client.insert.return_value = MagicMock(name="op")
        self.engine._create_vm(
            args, "test-instance", "test-disk", "us-central1", BuildState()
        )
        self.engine.instances_client.insert.assert_called_once()

    @patch("builtins.open", new_callable=mock_open, read_data="BuildSucceeded:")
    @patch("time.sleep")
    def test_monitor_build_success(self, mock_sleep, mock_open_file):
        from custom_image_utils.api_execution_engine import BuildState

        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        state = BuildState()

        mock_instance = MagicMock()
        mock_instance.status = "RUNNING"
        self.engine.instances_client.get.return_value = mock_instance

        mock_serial = MagicMock()
        mock_serial.contents = "startup-script: BuildSucceeded:\n"
        mock_serial.next_ = 100
        self.engine.instances_client.get_serial_port_output.return_value = mock_serial

        self.engine._monitor_build(args, "test-instance", "local-log.log", state)
        self.assertTrue(state.build_succeeded)

    def test_create_final_image_success(self):
        args = MagicMock()
        args.project_id = "test-project"
        args.image_name = "test-image"
        args.family = "test-family"
        args.storage_location = "us"

        self.engine.images_client.insert.return_value = MagicMock(name="op")
        self.engine._create_final_image(args, "test-disk")
        self.engine.images_client.insert.assert_called_once()

    def test_cleanup_vm_and_disk(self):
        from custom_image_utils.api_execution_engine import BuildState

        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"

        # Scenario 1: Both created -> Only VM delete is called (disk is auto-deleted with VM)
        state = BuildState(disk_created=True, vm_created=True)
        self.engine._cleanup(args, "test-instance", "test-disk", "test-image", state)
        self.engine.instances_client.delete.assert_called_once()
        self.engine.disks_client.delete.assert_not_called()

        # Scenario 2: Only disk created -> Only disk delete is called
        self.engine.instances_client.delete.reset_mock()
        self.engine.disks_client.delete.reset_mock()
        state2 = BuildState(disk_created=True, vm_created=False)
        self.engine._cleanup(args, "test-instance", "test-disk", "test-image", state2)
        self.engine.instances_client.delete.assert_not_called()
        self.engine.disks_client.delete.assert_called_once()

    def test_csv_metadata_parsing(self):
        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        args.machine_type = "n1-standard-4"
        args.service_account = "test-sa@project.iam.gserviceaccount.com"
        args.subnetwork = None
        args.network = "global/networks/default"
        args.no_external_ip = False
        args.accelerator = None
        args.metadata = 'key1="val1,val2",key2=val3'
        args.universe_domain = "googleapis.com"
        args.dataproc_version = "2.1.115"
        args.custom_sources_path = "gs://test-bucket/sources"
        args.shutdown_timer_in_sec = 300
        args.bucket_name = "test-bucket"
        args.gcs_base_path = "run-id"
        args.optional_components = None
        args.trusted_cert = ""

        self.engine.instances_client.insert.return_value = MagicMock(name="op")

        with patch("builtins.open", mock_open(read_data="echo test")):
            self.engine._create_vm(
                args, "test-instance", "test-disk", "us-central1", BuildState()
            )

        call_args = self.engine.instances_client.insert.call_args
        instance_resource = call_args.kwargs["instance_resource"]
        metadata_items = instance_resource.metadata.items

        metadata_dict = {item.key: item.value for item in metadata_items}
        self.assertEqual(metadata_dict.get("key1"), "val1,val2")
        self.assertEqual(metadata_dict.get("key2"), "val3")

    def test_dataproc_version_parsing_and_sorting(self):
        from custom_image_utils.api_execution_engine import _parse_dataproc_version

        v1 = _parse_dataproc_version("2.1.115-debian11")
        v2 = _parse_dataproc_version("2.0.50-debian10")
        v3 = _parse_dataproc_version("2.1.99-debian11")
        v4 = _parse_dataproc_version("2-1-115-debian11")

        self.assertEqual(v1, (2, 1, 115))
        self.assertEqual(v2, (2, 0, 50))
        self.assertEqual(v3, (2, 1, 99))
        self.assertEqual(v4, (2, 1, 115))
        self.assertTrue(v1 > v3)
        self.assertTrue(v3 > v2)

    @patch("custom_image_utils.smoke_test_runner.run")
    def test_run_smoke_test(self, mock_smoke_run):
        args = MagicMock()
        self.engine.run_smoke_test(args)
        mock_smoke_run.assert_called_once_with(args)

    def test_invalid_accelerator_count(self):
        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        args.machine_type = "n1-standard-4"
        args.service_account = "test-sa@project.iam.gserviceaccount.com"
        args.subnetwork = None
        args.network = "global/networks/default"
        args.no_external_ip = False
        args.accelerator = "type=nvidia-tesla-v100,count=two"
        args.universe_domain = "googleapis.com"
        args.dataproc_version = "2.1.115"
        args.custom_sources_path = "gs://test-bucket/sources"
        args.shutdown_timer_in_sec = 300
        args.bucket_name = "test-bucket"
        args.gcs_base_path = "run-id"
        args.metadata = None
        args.optional_components = None
        args.trusted_cert = ""

        with patch("builtins.open", mock_open(read_data="echo test")):
            with self.assertRaises(RuntimeError) as ctx:
                self.engine._create_vm(
                    args, "test-instance", "test-disk", "us-central1", BuildState()
                )
        self.assertIn(
            "Invalid accelerator count: two. Must be an integer.", str(ctx.exception)
        )

    # --- Helpers for the tests below -------------------------------------

    def _vm_args(self, **overrides):
        args = MagicMock()
        args.project_id = "test-project"
        args.zone = "us-central1-a"
        args.machine_type = "n1-standard-4"
        args.service_account = "test-sa@project.iam.gserviceaccount.com"
        args.subnetwork = None
        args.network = "global/networks/default"
        args.no_external_ip = False
        args.accelerator = None
        args.metadata = None
        args.universe_domain = "googleapis.com"
        args.dataproc_version = "2.1.115"
        args.custom_sources_path = "gs://test-bucket/sources"
        args.shutdown_timer_in_sec = 300
        args.bucket_name = "test-bucket"
        args.gcs_base_path = "run-id"
        args.optional_components = None
        args.trusted_cert = ""
        args.signing_secrets = {}
        for k, v in overrides.items():
            setattr(args, k, v)
        return args

    def _inserted_instance(self, args):
        self.engine.instances_client.insert.return_value = MagicMock(name="op")
        self.engine._create_vm(
            args, "test-instance", "test-disk", "us-central1", BuildState()
        )
        return self.engine.instances_client.insert.call_args.kwargs["instance_resource"]

    # --- Optional components ----------------------------------------------

    def test_optional_components_metadata(self):
        args = self._vm_args(optional_components="TRINO,DOCKER,SOLR")
        inst = self._inserted_instance(args)
        md = {i.key: i.value for i in inst.metadata.items}
        self.assertEqual(md["optional-components"], "TRINO.DOCKER-CE.SOLR-SERVER")

    def test_duplicate_metadata_keys_are_deduplicated(self):
        # examples/secure-boot/pre-init.sh passes universe-domain in --metadata.
        args = self._vm_args(
            universe_domain="googleapis.com",
            metadata="universe-domain=example-tpc.goog,dataproc-region=us-east1,"
            "startup-script-url=gs://other/run.sh",
        )
        inst = self._inserted_instance(args)
        keys = [i.key for i in inst.metadata.items]
        self.assertEqual(len(keys), len(set(keys)))
        md = {i.key: i.value for i in inst.metadata.items}
        # User --metadata wins over the defaults, as with gcloud.
        self.assertEqual(md["universe-domain"], "example-tpc.goog")
        self.assertEqual(md["dataproc-region"], "us-east1")
        # The engine's startup script cannot be replaced.
        self.assertEqual(
            md["startup-script-url"], "gs://test-bucket/run-id/sources/run.sh"
        )

    def test_no_optional_components_metadata_when_unset(self):
        inst = self._inserted_instance(self._vm_args())
        keys = {i.key for i in inst.metadata.items}
        self.assertNotIn("optional-components", keys)

    # --- Trusted cert / secure boot ---------------------------------------

    _SECRETS = {
        "public_secret_name": "efi-db-pub-key-0009",
        "private_secret_name": "efi-db-priv-key-0009",
        "secret_project": "test-project",
        "secret_version": "1",
    }

    def test_trusted_cert_sets_secret_metadata_and_secure_boot_on_2_2(self):
        args = self._vm_args(
            trusted_cert="tls/db.der",
            dataproc_version="2.2.50-debian12",
            signing_secrets=dict(self._SECRETS),
        )
        inst = self._inserted_instance(args)
        md = {i.key: i.value for i in inst.metadata.items}
        for k, v in self._SECRETS.items():
            self.assertEqual(md[k], v)
        self.assertTrue(inst.shielded_instance_config.enable_secure_boot)

    def test_secure_boot_handles_label_style_version(self):
        args = self._vm_args(
            trusted_cert="tls/db.der",
            dataproc_version="2-2-50-debian12",
            signing_secrets=dict(self._SECRETS),
        )
        inst = self._inserted_instance(args)
        self.assertTrue(inst.shielded_instance_config.enable_secure_boot)

    def test_no_secure_boot_before_2_2(self):
        args = self._vm_args(
            trusted_cert="tls/db.der",
            dataproc_version="2.1.115",
            signing_secrets=dict(self._SECRETS),
        )
        inst = self._inserted_instance(args)
        self.assertFalse(inst.shielded_instance_config.enable_secure_boot)

    def test_no_secure_boot_or_secrets_without_trusted_cert(self):
        args = self._vm_args(dataproc_version="2.2.50")
        inst = self._inserted_instance(args)
        keys = {i.key for i in inst.metadata.items}
        self.assertNotIn("public_secret_name", keys)
        self.assertFalse(inst.shielded_instance_config.enable_secure_boot)

    @patch("custom_image_utils.api_execution_engine.subprocess.check_output")
    def test_load_signing_secrets_parses_script_output(self, mock_out):
        mock_out.return_value = "modulus_md5sum=abc\n" + "".join(
            f"{k}={v}\n" for k, v in self._SECRETS.items()
        )
        secrets = self.engine._load_signing_secrets()
        for k, v in self._SECRETS.items():
            self.assertEqual(secrets[k], v)

    @patch("custom_image_utils.api_execution_engine.subprocess.check_output")
    def test_load_signing_secrets_failure_raises(self, mock_out):
        import subprocess

        mock_out.side_effect = subprocess.CalledProcessError(1, "bash")
        with self.assertRaises(RuntimeError) as ctx:
            self.engine._load_signing_secrets()
        self.assertIn("--trusted-cert=''", str(ctx.exception))

    @patch("custom_image_utils.api_execution_engine.subprocess.check_output")
    def test_load_signing_secrets_missing_key_raises(self, mock_out):
        mock_out.return_value = "public_secret_name=x\n"
        with self.assertRaises(RuntimeError):
            self.engine._load_signing_secrets()

    def _cert_args(self, tmpdir):
        import os

        cert = os.path.join(tmpdir, "db.der")
        with open(cert, "wb") as f:
            f.write(b"TRUSTED")
        args = MagicMock()
        args.project_id = "test-project"
        args.dataproc_base_image = "projects/cloud-dataproc/global/images/dataproc-2-2"
        args.storage_location = None
        args.trusted_cert = cert
        return args

    def _base_image_with_dbs(self, certs):
        import base64

        from google.cloud import compute_v1

        img = compute_v1.Image(
            shielded_instance_initial_state=compute_v1.InitialStateConfig(
                dbs=[
                    compute_v1.FileContentBuffer(
                        content=base64.urlsafe_b64encode(c).decode().rstrip("=")
                    )
                    for c in certs
                ]
            )
        )
        self.engine.images_client.get.return_value = img

    @patch.object(ApiExecutionEngine, "_read_default_certs")
    def test_prepare_source_image_adds_missing_certs(self, mock_certs):
        import base64
        import tempfile

        mock_certs.return_value = [b"TRUSTED", b"MSCA"]
        with tempfile.TemporaryDirectory() as d:
            args = self._cert_args(d)
            self._base_image_with_dbs([b"MSCA", b"OTHER"])
            state = BuildState()
            src = self.engine._prepare_source_image(args, "install-img", state)

        self.assertEqual(src, "projects/test-project/global/images/install-img")
        self.assertTrue(state.install_image_created)
        insert_kwargs = self.engine.images_client.insert.call_args.kwargs
        image = insert_kwargs["image_resource"]
        dbs = [
            base64.b64decode(db.content)
            for db in image.shielded_instance_initial_state.dbs
        ]
        self.assertEqual(dbs, [b"TRUSTED", b"MSCA", b"OTHER"])
        self.assertEqual(image.guest_os_features[0].type_, "UEFI_COMPATIBLE")
        self.assertNotIn("retry", insert_kwargs)

    @patch.object(ApiExecutionEngine, "_read_default_certs")
    def test_prepare_source_image_reuses_base_when_certs_present(self, mock_certs):
        import tempfile

        mock_certs.return_value = [b"TRUSTED", b"MSCA"]
        with tempfile.TemporaryDirectory() as d:
            args = self._cert_args(d)
            self._base_image_with_dbs([b"MSCA", b"TRUSTED"])
            state = BuildState()
            src = self.engine._prepare_source_image(args, "install-img", state)

        self.assertEqual(src, args.dataproc_base_image)
        self.assertFalse(state.install_image_created)
        self.engine.images_client.insert.assert_not_called()

    def test_prepare_source_image_skipped_without_trusted_cert(self):
        args = MagicMock()
        args.trusted_cert = ""
        args.dataproc_base_image = "projects/p/global/images/i"
        src = self.engine._prepare_source_image(args, "install-img", BuildState())
        self.assertEqual(src, "projects/p/global/images/i")
        self.engine.images_client.get.assert_not_called()

    def test_cleanup_deletes_install_image(self):
        args = MagicMock()
        state = BuildState(install_image_created=True)
        self.engine._cleanup(args, "vm", "disk", "install-img", state)
        self.engine.images_client.delete.assert_called_once()
        self.assertFalse(state.install_image_created)

    # --- Universe domain --------------------------------------------------

    def test_universe_domain_routes_clients(self):
        from google.cloud import compute_v1, storage

        compute_v1.ImagesClient.reset_mock()
        storage.Client.reset_mock()
        ApiExecutionEngine(universe_domain="example-tpc.goog")
        expected = {"universe_domain": "example-tpc.goog"}
        self.assertEqual(
            compute_v1.ImagesClient.call_args.kwargs["client_options"], expected
        )
        self.assertEqual(storage.Client.call_args.kwargs["client_options"], expected)

    def test_default_universe_domain_uses_default_endpoint(self):
        from google.cloud import compute_v1

        compute_v1.ImagesClient.reset_mock()
        ApiExecutionEngine(universe_domain="googleapis.com")
        self.assertIsNone(compute_v1.ImagesClient.call_args.kwargs["client_options"])

    # --- Inserts are not retried; state is recorded on accept ---------------

    def test_inserts_are_not_retried(self):
        args = self._vm_args(disk_size=50)
        state = BuildState()
        self.engine._create_disk(args, "d", "projects/p/global/images/i", state)
        self.assertNotIn("retry", self.engine.disks_client.insert.call_args.kwargs)
        self.assertTrue(state.disk_created)

        self.engine._create_vm(args, "vm", "d", "us-central1", state)
        self.assertNotIn("retry", self.engine.instances_client.insert.call_args.kwargs)
        self.assertTrue(state.vm_created)

        args.image_name = "img"
        args.family = "fam"
        args.storage_location = None
        self.engine._create_final_image(args, "d")
        self.assertNotIn("retry", self.engine.images_client.insert.call_args.kwargs)

    def test_disk_recorded_when_operation_wait_fails(self):
        args = self._vm_args(disk_size=50)
        state = BuildState()
        self.engine.compute_helper.wait_for_zone_operation.side_effect = TimeoutError(
            "slow"
        )
        with self.assertRaises(TimeoutError):
            self.engine._create_disk(args, "d", "projects/p/global/images/i", state)
        self.assertTrue(state.disk_created)

    def test_cleanup_deletes_disk_when_vm_never_existed(self):
        from google.api_core.exceptions import NotFound

        args = MagicMock()
        state = BuildState(disk_created=True, vm_created=True)
        self.engine.instances_client.delete.side_effect = NotFound("gone")
        self.engine._cleanup(args, "vm", "disk", "img", state)
        self.engine.disks_client.delete.assert_called_once()

    # --- Monitoring -------------------------------------------------------

    @patch("builtins.open", new_callable=mock_open, read_data="")
    @patch("time.sleep")
    def test_monitor_build_fails_fast_when_vm_deleted(self, mock_sleep, _open):
        from google.api_core.exceptions import NotFound

        args = MagicMock()
        args.build_timeout_sec = None
        self.engine.instances_client.get.side_effect = NotFound("deleted")
        with self.assertRaises(RuntimeError) as ctx:
            self.engine._monitor_build(args, "vm", "log", BuildState())
        self.assertIn("Lost access to build VM", str(ctx.exception))
        self.assertEqual(self.engine.instances_client.get.call_count, 1)

    @patch("builtins.open", new_callable=mock_open, read_data="")
    @patch("time.sleep")
    def test_monitor_build_retries_transient_errors(self, mock_sleep, _open):
        from google.api_core.exceptions import ServiceUnavailable

        args = MagicMock()
        args.build_timeout_sec = None
        stopped = MagicMock()
        stopped.status = "TERMINATED"
        self.engine.instances_client.get.side_effect = [
            ServiceUnavailable("blip"),
            stopped,
        ]
        self.engine.instances_client.get_serial_port_output.return_value = MagicMock(
            contents="startup-script: BuildSucceeded:\n", next_=1
        )
        state = BuildState()
        self.engine._monitor_build(args, "vm", "log", state)
        self.assertTrue(state.build_succeeded)

    @patch("builtins.open", new_callable=mock_open, read_data="")
    @patch("time.sleep")
    @patch("custom_image_utils.api_execution_engine.time.time")
    def test_monitor_build_honours_build_timeout(self, mock_time, _sleep, _open):
        args = MagicMock()
        args.build_timeout_sec = 100
        import itertools

        # Each clock read advances 60s (logging reads the clock too).
        mock_time.side_effect = itertools.count(0, 60)
        running = MagicMock()
        running.status = "RUNNING"
        self.engine.instances_client.get.return_value = running
        self.engine.instances_client.get_serial_port_output.return_value = MagicMock(
            contents=""
        )
        state = BuildState()
        self.engine._monitor_build(args, "vm", "log", state)
        self.assertFalse(state.build_succeeded)
        self.assertLessEqual(self.engine.instances_client.get.call_count, 2)


class TestComputeOperationHelper(unittest.TestCase):
    def setUp(self):
        for name in (
            "ZoneOperationsClient",
            "GlobalOperationsClient",
            "RegionOperationsClient",
        ):
            p = patch(f"google.cloud.compute_v1.{name}")
            p.start()
            self.addCleanup(p.stop)
        from custom_image_utils.compute_operation_helper import (
            ComputeOperationHelper,
        )

        self.helper = ComputeOperationHelper()

    @patch("time.sleep")
    def test_retries_transient_poll_errors(self, _sleep):
        from google.api_core.exceptions import ServiceUnavailable
        from google.cloud import compute_v1

        done = MagicMock(status=compute_v1.Operation.Status.DONE, error=None)
        self.helper.zone_client.get.side_effect = [ServiceUnavailable("503"), done]
        self.assertIs(self.helper.wait_for_zone_operation("p", "z", "op"), done)

    @patch("time.sleep")
    def test_non_transient_poll_error_raises(self, _sleep):
        from google.api_core.exceptions import PermissionDenied

        self.helper.global_client.get.side_effect = PermissionDenied("no")
        with self.assertRaises(PermissionDenied):
            self.helper.wait_for_global_operation("p", "op")

    @patch("time.sleep")
    @patch("custom_image_utils.compute_operation_helper.time.time")
    def test_no_default_timeout(self, mock_time, _sleep):
        from google.cloud import compute_v1

        # Far beyond the old 600s cap.
        mock_time.side_effect = [0] + [10_000 * i for i in range(1, 5)]
        pending = MagicMock(status=compute_v1.Operation.Status.RUNNING)
        done = MagicMock(status=compute_v1.Operation.Status.DONE, error=None)
        self.helper.global_client.get.side_effect = [pending, pending, pending, done]
        self.assertIs(self.helper.wait_for_global_operation("p", "op"), done)

    @patch("time.sleep")
    @patch("custom_image_utils.compute_operation_helper.time.time")
    def test_explicit_timeout(self, mock_time, _sleep):
        from google.cloud import compute_v1

        mock_time.side_effect = [0, 0, 700]
        pending = MagicMock(status=compute_v1.Operation.Status.RUNNING)
        self.helper.global_client.get.return_value = pending
        with self.assertRaises(TimeoutError):
            self.helper.wait_for_global_operation("p", "op", timeout_secs=600)


if __name__ == "__main__":
    unittest.main()
