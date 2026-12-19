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
"""Helper for waiting for Compute Engine long-running operations."""

import logging
import time

from google.api_core.exceptions import (
    BadRequest,
    Conflict,
    DeadlineExceeded,
    GoogleAPIError,
    NotFound,
    PermissionDenied,
)
from google.api_core.retry import Retry
from google.cloud import compute_v1

_LOG = logging.getLogger(__name__)

_POLL_INTERVAL_SECS = 5


def is_transient_error(e):
    """Returns True for API errors worth retrying (5xx, rate limits, timeouts)."""
    if isinstance(e, (NotFound, PermissionDenied, Conflict, BadRequest)):
        return False
    return isinstance(e, (GoogleAPIError, DeadlineExceeded))


DEFAULT_RETRY = Retry(
    initial=1.0,
    maximum=10.0,
    multiplier=2.0,
    predicate=is_transient_error,
)


class ComputeOperationHelper:
    """Helper to wait for Google Compute Engine long-running operations.

    By default the helpers wait until the operation finishes, as gcloud does:
    image creation from a large disk or into a multi-region storage location
    can take well over ten minutes. Pass timeout_secs to cap the wait.
    """

    def __init__(self, credentials=None, client_options=None):
        self.zone_client = compute_v1.ZoneOperationsClient(
            credentials=credentials, client_options=client_options
        )
        self.global_client = compute_v1.GlobalOperationsClient(
            credentials=credentials, client_options=client_options
        )
        self.region_client = compute_v1.RegionOperationsClient(
            credentials=credentials, client_options=client_options
        )

    def _wait(self, kind, operation_name, get_op, timeout_secs):
        start_time = time.time()
        while timeout_secs is None or time.time() - start_time < timeout_secs:
            try:
                op = get_op()
            except GoogleAPIError as e:
                if not is_transient_error(e):
                    raise
                _LOG.warning(
                    "Transient error polling %s operation %s (will retry): %s",
                    kind,
                    operation_name,
                    e,
                )
                time.sleep(_POLL_INTERVAL_SECS)
                continue
            if op.status == compute_v1.Operation.Status.DONE:
                if op.error:
                    raise RuntimeError(f"{kind} operation failed: {op.error}")
                return op
            time.sleep(_POLL_INTERVAL_SECS)
        raise TimeoutError(
            f"{kind} operation {operation_name} timed out after {timeout_secs}s"
        )

    def wait_for_zone_operation(self, project, zone, operation_name, timeout_secs=None):
        """Waits for a zonal operation to complete."""
        _LOG.info("Waiting for zonal operation %s in zone %s...", operation_name, zone)
        return self._wait(
            "Zonal",
            operation_name,
            lambda: self.zone_client.get(
                project=project,
                zone=zone,
                operation=operation_name,
                retry=DEFAULT_RETRY,
            ),
            timeout_secs,
        )

    def wait_for_global_operation(self, project, operation_name, timeout_secs=None):
        """Waits for a global operation to complete."""
        _LOG.info("Waiting for global operation %s...", operation_name)
        return self._wait(
            "Global",
            operation_name,
            lambda: self.global_client.get(
                project=project, operation=operation_name, retry=DEFAULT_RETRY
            ),
            timeout_secs,
        )

    def wait_for_region_operation(
        self, project, region, operation_name, timeout_secs=None
    ):
        """Waits for a regional operation to complete."""
        _LOG.info(
            "Waiting for regional operation %s in region %s...", operation_name, region
        )
        return self._wait(
            "Regional",
            operation_name,
            lambda: self.region_client.get(
                project=project,
                region=region,
                operation=operation_name,
                retry=DEFAULT_RETRY,
            ),
            timeout_secs,
        )
