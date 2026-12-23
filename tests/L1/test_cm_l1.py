# If not stated otherwise in this file or this component's LICENSE file the
# following copyright and licenses apply:
#
# Copyright 2026 RDK Management
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Cable Modem L1: static in-script cases and profile-driven dynamic cases.

Every test exercises one real Cable Modem HAL function (cm_hal.h); the ``api`` of each
``hal_case`` marker / profile section is the HAL function name, and the case numbers are
the Valid/Invalid Case IDs of the L1 workbook (Cable_Modem_HAL_Testcases).

Dynamic cases take their inputs from configs/cm_hal.json (getters with buffer sizes,
GetUsStatus, MDD IP mode, upstream channel id, start frequency, event log, CPE list,
market, download URL, firmware update + factory reset, LED flash, SNMPv3 kickstart and
the ReinitMac threshold). Static cases keep their inputs in this script as
``pytest.param`` rows with ``hal_case`` metadata.

The script is library-agnostic: it only uses the public cm_hal.h API and never assumes
the values of a particular modem. Everything that depends on the library under test (a
reachable download URL and filename) comes from the ``download_fixture`` section of the
profile. Tests that change configuration (download URL/interface, MDD IP mode, upstream
channel id, ReinitMac threshold) snapshot the value first and restore it afterwards.
Tests that can disturb a live modem (re-initialisation, retuning, MAC reinit, firmware
download, reboot, factory reset, SNMPv3 re-initialisation, LED) carry ``dut_write`` and
run only with ``--allow-dut-state-changes``.

Workbook rows with no defined expectation (fault injection, TBD results) are listed in
``_UNSUPPORTED_ROWS`` and reported as explicit skips so every row stays traceable. The
TBD rows of the optional APIs (104, 131) are in ``_OPTIONAL_API_TBD_ROWS`` instead: they
are skipped by the missing-API check first and reach their TBD skip only when the DUT
provides the API.
The undersized-buffer cases of cm_hal_GetMarket (99 bytes) and docsis_getCMStatus (5
bytes) do run: the DUT dispatcher hands character-buffer getters a guarded buffer, so a
HAL that overruns it is reported as RETURN_ERR instead of corrupting memory. These HAL
getters have no length argument, so such a case fails only if the HAL really writes more
than it was given. The vendor docsis_getCMStatus copies a status string of 6-32 bytes, so
5 bytes is the largest buffer that is too small for every possible status; a 39-byte
buffer would hold all of them and return RETURN_OK. Read-only getters whose value cannot
be forced through the HAL (docsis_LLDgetEnableStatus, docsis_IsEnergyDetected) accept
either value.

Four HAL APIs are optional because some vendor libraries (for example Broadcom's
libcm_mgnt.so) do not export them: docsis_GetUsStatus, cm_hal_HTTP_LED_Flash,
cm_hal_set_ReinitMacThreshold and cm_hal_get_ReinitMacThreshold. The DUT dispatcher
(cmhal_apis.c) compiles each one only when its VTS_CM_HAS_GET_US_STATUS /
VTS_CM_HAS_HTTP_LED_FLASH / VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD /
VTS_CM_HAS_GET_REINIT_MAC_THRESHOLD flag is defined (CMake sets it when the HAL
provides the symbol). Without the flag the API is missing from ``--list-apis`` and its
tests are skipped as "API not provided by deployed VL".

libcm_mgnt.so exports none of the four, so against it the flags stay undefined and all 10
workbook rows of these APIs (10-12, 104-106 and 131-134) are skipped by the missing-API
skip ("API not provided by deployed VL"). Only the symbols exported by the library under
test matter; nothing in the tests or the dispatcher depends on the stand-in cm_hal.c.
"""
from contextlib import contextmanager
import json

import pytest

from framework.core.core import selected_profile
from framework.raft.execution import (
    assert_equal, field, run, run_reboot, text_field,
)
from configs.cm_settings import (
    DOWNLOAD_CALL_TIMEOUT_SECONDS, answered, reboot_recovery as extended_recovery,
    request_timed_out, wait_for_download_completion,
)
from framework.reports.reporting import emit

pytestmark = [pytest.mark.raft, pytest.mark.component("cm"), pytest.mark.L1]

COMPONENT = "cm"

# Download interface labels used in test ids (``-k wan`` / ``-k erouter``) and the
# cm_hal_Set_HTTP_Download_Interface value each one stands for.
INTERFACES = {"wan": 0, "erouter": 1}

# Documented cm_hal_Get_HTTP_Download_Status domain: 0 not started, 1-99 progress,
# 100 complete, 400-407 and 500 failures.
_DOWNLOAD_STATUS_DOMAIN = {0, *range(1, 101), *range(400, 408), 500}

# docsis_SetMddIpModeOverride accepts these; APM and DualStack can only be reported.
_SETTABLE_MDD_MODES = ("", "ipv4Only", "ipv6Only", "honorMdd")
_KNOWN_MDD_MODES = {*_SETTABLE_MDD_MODES, "APM", "DualStack"}

# cm_hal_set_ReinitMacThreshold value used by the set/get round-trip cases (workbook
# rows 132 and 134).
CONFIGURED_THRESHOLD = 1


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _download_target(config):
    """Library-specific download URL/filename from the profile's download_fixture."""
    fixture = selected_profile(config, COMPONENT).get("download_fixture")
    if (not isinstance(fixture, dict)
            or any(not isinstance(fixture.get(key), str) or not fixture[key]
                   for key in ("url", "filename"))):
        raise pytest.UsageError("Profile requires download_fixture {url, filename}")
    return fixture


@pytest.fixture
def download_target(request):
    """Library-specific reachable download URL and filename from the profile."""
    return _download_target(request.config)


@pytest.fixture
def reboot_recovery(request):
    """Optional 'reboot_recovery' profile section: settle/timeout/poll seconds."""
    recovery = selected_profile(request.config, COMPONENT).get("reboot_recovery", {})
    if not isinstance(recovery, dict):
        raise pytest.UsageError("Profile 'reboot_recovery' must be an object")
    return recovery


@pytest.fixture
def factory_reset_recovery(request):
    """Optional 'factory_reset_recovery' profile section: DUT reprovisioning hooks.

    A factory reset can wipe network/SSH settings or the dispatcher. host_command (test
    host) and dut_command (DUT) bring management access and the backend back; see
    execution.run_reboot. Defaults to no hooks.
    """
    section = selected_profile(request.config, COMPONENT).get("factory_reset_recovery", {})
    if not isinstance(section, dict):
        raise pytest.UsageError("Profile 'factory_reset_recovery' must be an object")
    return section


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _expand(value):
    """Expand '@repeat:<char>:<count>' profile tokens used for length-limit cases."""
    if isinstance(value, str) and value.startswith("@repeat:"):
        _, char, count = value.split(":", 2)
        assert len(char) == 1 and count.isdigit() and 0 < int(count) <= 4096, (
            f"Invalid repeat token: {value}")
        return char * int(count)
    return value


def _json(**fields):
    return json.dumps(fields, separators=(",", ":"), allow_nan=False)


def _pointer(selector):
    """Map a profile pointer selector to the CLI --output-pointer value (None = valid)."""
    assert selector == "DEFAULT" or selector == "NULL" or selector.startswith("NULL_"), (
        f"Unsupported pointer selector: {selector}")
    return None if selector == "DEFAULT" else selector


def _buffer_parameters(buffer_size):
    """Flat --buffer-size parameter for character-buffer getters (None = HAL default)."""
    if buffer_size == "DEFAULT":
        return None
    assert type(buffer_size) is int and 1 <= buffer_size <= 4096, (
        f"Unsupported buffer size: {buffer_size!r}")
    return {"buffer-size": buffer_size}


def _case(api, case_type, case_id, *extra):
    """Marks of one workbook case: optional extra marks plus its hal_case metadata."""
    return [*extra, pytest.mark.hal_case(api=api, case_type=case_type, case_id=case_id)]


def _getter_cases(api, *, invalid=(("NULL", 1),), valid=(("DEFAULT", 1),), extra=()):
    """Static (case_type, output_pointer, expected_status) rows of a pointer getter.

    invalid / valid are (output_pointer selector, workbook case number) pairs; extra marks
    (for example dut_write) apply to the valid cases only.
    """
    cases = []
    for pointer, number in invalid:
        cases.append(pytest.param(
            "invalid", pointer, -1, id=f"invalid-TC{number:03d}-{pointer}",
            marks=_case(api, "invalid", number)))
    for pointer, number in valid:
        cases.append(pytest.param(
            "valid", pointer, 0, id=f"valid-TC{number:03d}-{pointer}",
            marks=_case(api, "valid", number, *extra)))
    return cases


def _hal(raft_env, api, payload=None, *, output_pointer=None, parameters=None,
         timeout_seconds=None):
    # An explicit per-call budget marks a long-running call (download, factory reset).
    # The CLI timing out on those is expected (see configs/cm_settings.py), not a lost
    # backend, so the framework's infrastructure recovery is disabled for them.
    return run(COMPONENT, raft_env, api, payload,
               output_pointer=output_pointer, parameters=parameters,
               timeout_seconds=timeout_seconds,
               infra_recovery=timeout_seconds is None)


def _hal_reboot(raft_env, api, recovery, payload=None, reprovision=None,
                timeout_seconds=None):
    """Call an API that reboots a real DUT and wait for the backend to come back.

    Later tests run only after this returns, so they never talk to a DUT that is still
    rebooting. See execution.run_reboot. Pass reprovision (factory_reset_recovery) for
    destructive resets.

    The recovery window is the extended one from configs/cm_settings.py: a reboot (and a
    download still running after the call's own wait) is slow on a real DUT.
    """
    return run_reboot(COMPONENT, raft_env, api, payload,
                      recovery=extended_recovery(recovery), reprovision=reprovision,
                      timeout_seconds=timeout_seconds)


def _precondition(raft_env, api, payload=None, **kwargs):
    result = _hal(raft_env, api, payload, **kwargs)
    assert_equal(field(result["output"], "status"), 0, f"precondition {api}",
                 f"precondition failed: {api}")
    return result


def _verify(result, case_type, expected_status, context):
    """Check the API status and the matching CLI exit (0 ok, 1 HAL rejection)."""
    actual_status = field(result["output"], "status")
    assert_equal(actual_status, expected_status, "API status", (
        f"{case_type}: {context}; expected status={expected_status}, "
        f"actual={actual_status}"))
    expected_exit = 0 if expected_status == 0 else 1
    assert_equal(result["returncode"], expected_exit, "CLI exit", (
        f"{case_type}: {context}; expected CLI exit={expected_exit}, "
        f"actual={result['returncode']}"))


def _verify_reboot(result, case_type, expected_status, context):
    """_verify() for a reboot-aware call.

    If the DUT rebooted before the framed response arrived, the HAL status cannot be
    read; run_reboot has already proven the reboot (boot id changed) and the recovery
    of the backend, so only the reboot itself is recorded.
    """
    # An unanswered call (CLI wait expired during a long download/install, or the
    # session dropped by the reboot) counts only if the boot id proves a reboot.
    if result["response_lost"] or (not answered(result) and result.get("rebooted")):
        emit("REBOOT", f"{case_type}: {context}; response lost to the reboot, HAL status "
             "not observable (DUT reboot and backend recovery verified)", "complete")
        assert_equal(expected_status, 0, "reboot only follows a successful request",
                     f"{case_type}: {context}; a lost response is only valid for status 0")
        return
    _verify(result, case_type, expected_status, context)


def _getter(raft_env, api, case_type, output_pointer, expected_status, *,
            integers=(), texts=(), positive=(), parameters=None):
    """Call a pointer getter and check status, CLI exit and the reported fields.

    integers / texts must each be present exactly once in a successful response (text
    fields may be empty); positive names are integers that must also be at least 1.
    """
    result = _hal(raft_env, api, output_pointer=_pointer(output_pointer),
                  parameters=parameters)
    _verify(result, case_type, expected_status, f"output_pointer={output_pointer}")
    if expected_status == 0:
        for name in (*integers, *positive):
            field(result["output"], name)
        for name in positive:
            assert field(result["output"], name) > 0, f"{name} must be non-zero"
        for name in texts:
            text_field(result["output"], name)
    return result


# --- download flow (same waiting model as the fwupgrade L1 script) -----------

def _download(raft_env):
    """Call cm_hal_HTTP_Download from the test with the largest per-call wait.

    A real download takes about 10 minutes, longer than one CLI call may wait, so the
    call may come back unanswered while the DUT is still downloading; see
    _finish_download. An asynchronous HAL may also answer status 0 (RETURN_OK) while the
    transfer is still active, so after a successful response this waits for download
    status 100; callers (and the next interface case) then never overlap a running
    download and reboot_ready is not 2. A rejected request (status != 0) returns at once.
    The wait values live in configs/cm_settings.py.
    """
    result = _hal(raft_env, "cm_hal_HTTP_Download",
                  timeout_seconds=DOWNLOAD_CALL_TIMEOUT_SECONDS)
    if answered(result) and field(result["output"], "status") == 0:
        wait_for_download_completion(COMPONENT, raft_env)
    return result


def _finish_download(raft_env, result):
    """If the download call timed out waiting for its response, wait for completion.

    Polling is allowed only when the CLI reports that it sent the request and its own
    wait expired (request_timed_out). Any other unanswered outcome, such as a connect
    failure, means the request may never have reached the HAL, so a retained
    download_status of 100 from an earlier run must not satisfy the test.
    """
    if answered(result):
        return
    assert request_timed_out(result), (
        "download call was not answered and the CLI did not report a response timeout "
        f"(exit={result.get('returncode')}); the request may not have reached the HAL: "
        f"{result['output'].strip()[:200]!r}")
    emit("DOWNLOAD", "download request sent but its response timed out; the download "
         "continues on the DUT, polling cm_hal_Get_HTTP_Download_Status", "waiting")
    wait_for_download_completion(COMPONENT, raft_env)


def _precondition_download(raft_env):
    """Download as a precondition: status 0 from the call, or completed after waiting."""
    result = _download(raft_env)
    if answered(result):
        assert_equal(field(result["output"], "status"), 0, "precondition download",
                     "precondition failed: cm_hal_HTTP_Download")
    else:
        _finish_download(raft_env, result)


def _download_fixture(target, label):
    assert label in INTERFACES, f"Unsupported download interface label: {label}"
    return {**target, "interface": INTERFACES[label]}


def _configure_download(raft_env, fixture):
    """Configure the download in the HAL spec order: URL, then interface."""
    _precondition(raft_env, "cm_hal_Set_HTTP_Download_Url",
                  _json(url=fixture["url"], filename=fixture["filename"]))
    _precondition(raft_env, "cm_hal_Set_HTTP_Download_Interface",
                  _json(interface=fixture["interface"]))


# --- snapshot / restore of configuration the tests change --------------------

@contextmanager
def _preserved_download_config(raft_env):
    """Snapshot the download URL, filename and interface; put them back afterwards.

    A DUT that has nothing configured yet reports a failure status from the GETs (or
    empty strings); there is nothing to restore in that case.
    """
    saved = {}
    url = _hal(raft_env, "cm_hal_Get_HTTP_Download_Url")
    if answered(url) and field(url["output"], "status") == 0:
        saved_url = text_field(url["output"], "url")
        saved_filename = text_field(url["output"], "filename")
        if saved_url and saved_filename:
            saved["url"] = (saved_url, saved_filename)
    interface = _hal(raft_env, "cm_hal_Get_HTTP_Download_Interface")
    if answered(interface) and field(interface["output"], "status") == 0:
        saved["interface"] = field(interface["output"], "interface")
    try:
        yield saved
    finally:
        if "url" in saved:
            _precondition(raft_env, "cm_hal_Set_HTTP_Download_Url",
                          _json(url=saved["url"][0], filename=saved["url"][1]))
        if "interface" in saved:
            _precondition(raft_env, "cm_hal_Set_HTTP_Download_Interface",
                          _json(interface=saved["interface"]))


@contextmanager
def _preserved_mdd_mode(raft_env):
    """Snapshot the MDD IP mode override; restore it when it can be set through the HAL."""
    snapshot = _precondition(raft_env, "docsis_GetMddIpModeOverride")
    original = text_field(snapshot["output"], "mdd_ip_mode_override")
    try:
        yield original
    finally:
        if original in _SETTABLE_MDD_MODES:
            _precondition(raft_env, "docsis_SetMddIpModeOverride", _json(value=original))
        else:
            emit("RESTORE", f"MDD IP mode {original!r} cannot be set through the HAL; "
                 "left unchanged", "warning")


@contextmanager
def _preserved_threshold(raft_env):
    """Snapshot the ReinitMac threshold; restore it afterwards."""
    snapshot = _precondition(raft_env, "cm_hal_get_ReinitMacThreshold")
    original = field(snapshot["output"], "reinit_mac_threshold")
    try:
        yield original
    finally:
        _precondition(raft_env, "cm_hal_set_ReinitMacThreshold", _json(value=original))


# ---------------------------------------------------------------------------
# Initialisation (workbook rows 1-4)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="initialization")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001", marks=_case(
        "cm_hal_InitDB", "valid", 1, pytest.mark.dut_write))],
)
def test_01_cm_hal_InitDB(raft_env, case_type, expected_status):
    result = _hal(raft_env, "cm_hal_InitDB")
    _verify(result, case_type, expected_status, "initial call")


@pytest.mark.feature(name="initialization")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001", marks=_case(
        "docsis_InitDS", "valid", 1, pytest.mark.dut_write))],
)
def test_02_docsis_InitDS(raft_env, case_type, expected_status):
    result = _hal(raft_env, "docsis_InitDS")
    _verify(result, case_type, expected_status, "initial call")


@pytest.mark.feature(name="initialization")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001", marks=_case(
        "docsis_InitUS", "valid", 1, pytest.mark.dut_write))],
)
def test_03_docsis_InitUS(raft_env, case_type, expected_status):
    result = _hal(raft_env, "docsis_InitUS")
    _verify(result, case_type, expected_status, "initial call")


# ---------------------------------------------------------------------------
# CM status and channel information (rows 5-22)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="cm_status")
@pytest.mark.profile(
    section="docsis_getCMStatus",
    groups=("valid", "invalid"),
    inputs={"output_pointer": "cm_status", "buffer_size": "buffer_size"},
    expected={"expected_status": "expected_status"},
)
def test_04_docsis_getCMStatus(
    raft_env, api_name, case_type, output_pointer, buffer_size, expected_status,
):
    """Validate the CM status getter (NULL, 40-byte minimum buffer, default buffer).

    Invalid Case 2 hands the HAL a 5-byte buffer (workbook: cm_status < 40-byte buffer).
    The HAL has no length argument and writes a status string of 6-32 bytes, so 5 bytes
    is too small for every possible status and the guarded buffer reports the overrun as
    RETURN_ERR. A 39-byte buffer would still hold every status and return RETURN_OK.
    """
    result = _hal(raft_env, api_name, output_pointer=_pointer(output_pointer),
                  parameters=_buffer_parameters(buffer_size))
    _verify(result, case_type, expected_status,
            f"cm_status={output_pointer}, buffer_size={buffer_size}")
    if expected_status == 0:
        assert text_field(result["output"], "cm_status"), "cm_status must not be empty"


@pytest.mark.feature(name="channel_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetDSChannel"))
def test_05_docsis_GetDSChannel(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetDSChannel", case_type, output_pointer, expected_status)


@pytest.mark.feature(name="channel_info")
@pytest.mark.profile(
    section="docsis_GetUsStatus",
    groups=("valid", "invalid"),
    inputs={"index": "index", "pinfo": "pinfo"},
    expected={"expected_status": "expected_status"},
)
def test_06_docsis_GetUsStatus(
    raft_env, api_name, case_type, index, pinfo, expected_status,
):
    """Validate the upstream channel status for an index (NULL pinfo, out-of-range index)."""
    result = _hal(raft_env, api_name, output_pointer=_pointer(pinfo),
                  parameters={"index": index})
    _verify(result, case_type, expected_status, f"index={index}, pinfo={pinfo}")
    if expected_status == 0:
        field(result["output"], "channel_id")
        text_field(result["output"], "frequency")
        text_field(result["output"], "lock_status")


@pytest.mark.feature(name="channel_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetUSChannel"))
def test_07_docsis_GetUSChannel(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetUSChannel", case_type, output_pointer, expected_status)


@pytest.mark.feature(name="docsis_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetDOCSISInfo"))
def test_08_docsis_GetDOCSISInfo(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetDOCSISInfo", case_type, output_pointer, expected_status,
            integers=("max_cpe_allowed",),
            texts=("docsis_version", "data_reg_complete", "core_version"))


@pytest.mark.feature(name="channel_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("docsis_GetNumOfActiveTxChannels"))
def test_09_docsis_GetNumOfActiveTxChannels(
    raft_env, case_type, output_pointer, expected_status,
):
    _getter(raft_env, "docsis_GetNumOfActiveTxChannels", case_type, output_pointer,
            expected_status, integers=("active_tx_channels",))


@pytest.mark.feature(name="channel_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("docsis_GetNumOfActiveRxChannels"))
def test_10_docsis_GetNumOfActiveRxChannels(
    raft_env, case_type, output_pointer, expected_status,
):
    _getter(raft_env, "docsis_GetNumOfActiveRxChannels", case_type, output_pointer,
            expected_status, integers=("active_rx_channels",))


@pytest.mark.feature(name="channel_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetErrorCodewords"))
def test_11_docsis_GetErrorCodewords(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetErrorCodewords", case_type, output_pointer, expected_status,
            integers=("unerrored_codewords", "correctable_codewords",
                      "uncorrectable_codewords"))


# ---------------------------------------------------------------------------
# MDD IP mode override (rows 23-33)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="mdd_ip_mode")
@pytest.mark.profile(
    section="docsis_GetMddIpModeOverride",
    groups=("valid", "invalid"),
    inputs={"output_pointer": "pValue", "buffer_size": "buffer_size"},
    expected={"expected_status": "expected_status"},
)
def test_12_docsis_GetMddIpModeOverride(
    raft_env, api_name, case_type, output_pointer, buffer_size, expected_status,
):
    """Validate the MDD IP mode getter (NULL, default buffer, 64-byte minimum buffer)."""
    result = _hal(raft_env, api_name, output_pointer=_pointer(output_pointer),
                  parameters=_buffer_parameters(buffer_size))
    _verify(result, case_type, expected_status,
            f"pValue={output_pointer}, buffer_size={buffer_size}")
    if expected_status == 0:
        mode = text_field(result["output"], "mdd_ip_mode_override")
        assert mode in _KNOWN_MDD_MODES, f"unexpected MDD IP mode {mode!r}"


@pytest.mark.dut_write
@pytest.mark.feature(name="mdd_ip_mode")
@pytest.mark.profile(
    section="docsis_SetMddIpModeOverride",
    groups=("valid",),
    inputs={"value": "value"},
    expected={"expected_status": "expected_status"},
)
def test_13_docsis_SetMddIpModeOverride_valid(
    raft_env, api_name, case_type, value, expected_status,
):
    """Set each supported MDD IP mode (empty string clears the override); restore after."""
    with _preserved_mdd_mode(raft_env):
        result = run(COMPONENT, raft_env, api_name, _json(value=value))
        _verify(result, case_type, expected_status, f"value={value!r}")
        stored = _precondition(raft_env, "docsis_GetMddIpModeOverride")["output"]
        if value:
            assert_equal(text_field(stored, "mdd_ip_mode_override"), value,
                         "stored MDD IP mode")


@pytest.mark.feature(name="mdd_ip_mode")
@pytest.mark.profile(
    section="docsis_SetMddIpModeOverride",
    groups=("invalid",),
    inputs={"value": "value"},
    expected={"expected_status": "expected_status"},
)
def test_14_docsis_SetMddIpModeOverride_invalid(
    raft_env, api_name, case_type, value, expected_status,
):
    """Rejected modes (APM, DualStack, unknown text, NULL) must leave the mode unchanged."""
    with _preserved_mdd_mode(raft_env) as original:
        result = run(COMPONENT, raft_env, api_name, _json(value=value))
        _verify(result, case_type, expected_status, f"value={value!r}")
        current = _precondition(raft_env, "docsis_GetMddIpModeOverride")["output"]
        assert_equal(text_field(current, "mdd_ip_mode_override"), original,
                     "MDD IP mode after rejected request")


# ---------------------------------------------------------------------------
# Upstream channel id and downstream frequency (rows 34-39)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="us_channel_id")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001",
                  marks=_case("docsis_GetUSChannelId", "valid", 1))],
)
def test_15_docsis_GetUSChannelId(raft_env, case_type, expected_status):
    result = _hal(raft_env, "docsis_GetUSChannelId")
    _verify(result, case_type, expected_status, "query upstream channel id")
    channel_id = field(result["output"], "us_channel_id")
    assert 0 <= channel_id <= 255, f"upstream channel id {channel_id} is outside 0..255"


@pytest.mark.dut_write
@pytest.mark.feature(name="us_channel_id")
@pytest.mark.profile(
    section="docsis_SetUSChannelId",
    groups=("valid", "invalid"),
    inputs={"index": "index"},
    expected={"expected_status": "expected_status"},
)
def test_16_docsis_SetUSChannelId(raft_env, api_name, case_type, index, expected_status):
    """The HAL function is void: verify the effect through docsis_GetUSChannelId."""
    original = field(
        _precondition(raft_env, "docsis_GetUSChannelId")["output"], "us_channel_id")
    try:
        result = run(COMPONENT, raft_env, api_name, _json(index=index))
        _verify(result, case_type, expected_status, f"index={index}")
        after = field(_precondition(raft_env, "docsis_GetUSChannelId")["output"],
                      "us_channel_id")
        assert 0 <= after <= 255, f"upstream channel id {after} is outside 0..255"
        if case_type == "valid":
            assert_equal(after, index, "upstream channel id after set")
    finally:
        _precondition(raft_env, "docsis_SetUSChannelId", _json(index=original))


@pytest.mark.feature(name="downstream_frequency")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001",
                  marks=_case("docsis_GetDownFreq", "valid", 1))],
)
def test_17_docsis_GetDownFreq(raft_env, case_type, expected_status):
    result = _hal(raft_env, "docsis_GetDownFreq")
    _verify(result, case_type, expected_status, "query main downstream frequency")
    assert field(result["output"], "down_freq") >= 0, "frequency must be in Hertz (>= 0)"


@pytest.mark.dut_write
@pytest.mark.feature(name="downstream_frequency")
@pytest.mark.profile(
    section="docsis_SetStartFreq",
    groups=("valid", "invalid"),
    inputs={"value": "value"},
    expected={"expected_status": "expected_status"},
)
def test_18_docsis_SetStartFreq(raft_env, api_name, case_type, value, expected_status):
    """Set the start frequency; the profile value CURRENT means the frequency in use.

    The workbook does not specify a frequency (open question), so the default case
    re-applies the main downstream frequency read through docsis_GetDownFreq.
    """
    original = field(_precondition(raft_env, "docsis_GetDownFreq")["output"], "down_freq")
    frequency = original if value == "CURRENT" else value
    try:
        result = run(COMPONENT, raft_env, api_name, _json(value=frequency))
        _verify(result, case_type, expected_status, f"frequency={frequency} Hz")
    finally:
        _precondition(raft_env, "docsis_SetStartFreq", _json(value=original))


# ---------------------------------------------------------------------------
# Event log (rows 40-45)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="event_log")
@pytest.mark.profile(
    section="docsis_GetDocsisEventLogItems",
    groups=("valid", "invalid"),
    inputs={"output_pointer": "entryArray", "length": "len"},
    expected={"expected_status": "expected_status"},
)
def test_19_docsis_GetDocsisEventLogItems(
    raft_env, api_name, case_type, output_pointer, length, expected_status,
):
    """The HAL returns the number of entries written, not a status.

    Valid: 0 <= count <= len. Invalid (NULL array, len 0, negative len; workbook rows 40,
    42, 43): nothing can be written, so the count must be 0. The function has no
    RETURN_ERR path, so the dispatcher status stays 0 and the rejection is the zero count.
    """
    result = _hal(raft_env, api_name, output_pointer=_pointer(output_pointer),
                  parameters={"len": length})
    _verify(result, case_type, expected_status, f"entryArray={output_pointer}, len={length}")
    count = field(result["output"], "event_count")
    if case_type == "invalid":
        assert_equal(count, 0, "event count", (
            f"invalid: entryArray={output_pointer}, len={length}; expected 0 entries, "
            f"actual={count}"))
        return
    assert 0 <= count <= length, f"event count {count} is outside 0..{length}"


@pytest.mark.feature(name="event_log")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001", marks=_case(
        "docsis_ClearDocsisEventLog", "valid", 1, pytest.mark.dut_write))],
)
def test_20_docsis_ClearDocsisEventLog(raft_env, case_type, expected_status):
    # The HAL clears the log asynchronously; only the request status can be checked.
    result = _hal(raft_env, "docsis_ClearDocsisEventLog")
    _verify(result, case_type, expected_status, "clear the DOCSIS event log")


# ---------------------------------------------------------------------------
# DHCP and CPE information (rows 46-56)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="dhcp_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("cm_hal_GetDHCPInfo"))
def test_21_cm_hal_GetDHCPInfo(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "cm_hal_GetDHCPInfo", case_type, output_pointer, expected_status,
            integers=("lease_time_remaining",),
            texts=("ip_address", "mac_address", "docsis_dhcp_status"))


@pytest.mark.feature(name="dhcp_info")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("cm_hal_GetIPv6DHCPInfo"))
def test_22_cm_hal_GetIPv6DHCPInfo(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "cm_hal_GetIPv6DHCPInfo", case_type, output_pointer, expected_status,
            integers=("ipv6_lease_time_remaining",),
            texts=("ipv6_address", "ipv6_prefix"))


@pytest.mark.feature(name="cpe_list")
@pytest.mark.profile(
    section="cm_hal_GetCPEList",
    groups=("valid", "invalid"),
    inputs={"lan_mode": "lan_mode", "pointer": "pointer"},
    expected={"expected_status": "expected_status"},
)
def test_23_cm_hal_GetCPEList(
    raft_env, api_name, case_type, lan_mode, pointer, expected_status,
):
    """Validate the CPE list (NULL pointers, router/bridge modes, bad LAN modes)."""
    lan_mode = _expand(lan_mode)
    result = _hal(raft_env, api_name, output_pointer=_pointer(pointer),
                  parameters={"lan-mode": lan_mode})
    _verify(result, case_type, expected_status,
            f"lan_mode={lan_mode!r:.40}, pointer={pointer}")
    if expected_status == 0:
        assert field(result["output"], "cpe_count") >= 0


# ---------------------------------------------------------------------------
# Market (rows 57-59)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="market")
@pytest.mark.profile(
    section="cm_hal_GetMarket",
    groups=("valid", "invalid"),
    inputs={"output_pointer": "market", "buffer_size": "buffer_size"},
    expected={"expected_status": "expected_status"},
)
def test_24_cm_hal_GetMarket(
    raft_env, api_name, case_type, output_pointer, buffer_size, expected_status,
):
    """Validate the market getter (NULL, 99-byte undersized buffer, 100-byte minimum).

    The HAL has no length argument, so the DUT dispatcher passes a guarded buffer and
    reports RETURN_ERR when the HAL needs more room than the 99 bytes it was given.
    """
    result = _hal(raft_env, api_name, output_pointer=_pointer(output_pointer),
                  parameters=_buffer_parameters(buffer_size))
    _verify(result, case_type, expected_status,
            f"market={output_pointer}, buffer_size={buffer_size}")
    if expected_status == 0:
        assert text_field(result["output"], "market"), "market must not be empty"


# ---------------------------------------------------------------------------
# Firmware download configuration (rows 60-74)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="download_url")
@pytest.mark.profile(
    section="cm_hal_Set_HTTP_Download_Url",
    groups=("valid", "invalid"),
    inputs={"url": "url", "filename": "filename"},
    expected={"expected_status": "expected_status"},
)
def test_25_cm_hal_Set_HTTP_Download_Url(
    raft_env, api_name, case_type, url, filename, expected_status,
):
    """Validate download URL SET using cases from the selected JSON profile."""
    url, filename = _expand(url), _expand(filename)
    with _preserved_download_config(raft_env):
        result = run(COMPONENT, raft_env, api_name, _json(url=url, filename=filename))
        _verify(result, case_type, expected_status,
                f"url={url!r:.60}, filename={filename!r:.60}")
        if expected_status == 0:
            # Read back what was just configured; no assumption on defaults.
            stored = _precondition(raft_env, "cm_hal_Get_HTTP_Download_Url")["output"]
            assert_equal(text_field(stored, "url"), url, "stored URL")
            assert_equal(text_field(stored, "filename"), filename, "stored filename")


@pytest.mark.feature(name="download_url")
@pytest.mark.profile(
    section="cm_hal_Get_HTTP_Download_Url",
    groups=("valid", "invalid"),
    inputs={"url_pointer": "pHttpUrl", "filename_pointer": "pfilename"},
    expected={"expected_status": "expected_status"},
)
def test_26_cm_hal_Get_HTTP_Download_Url(
    request, raft_env, api_name, case_type, url_pointer, filename_pointer, expected_status,
):
    """Validate download URL GET using cases from the selected JSON profile."""
    # The CLI adapter nulls one output pointer per call: NULL = pHttpUrl,
    # NULL_FILENAME = pfilename.
    nulls = []
    if _pointer(url_pointer):
        nulls.append("NULL")
    if _pointer(filename_pointer):
        nulls.append("NULL_FILENAME")
    assert len(nulls) <= 1, "The CLI can NULL only one output pointer per call"
    target = None
    with _preserved_download_config(raft_env):
        if expected_status == 0:
            # A fresh DUT has no download URL configured, so the valid case sets the
            # profile's URL and filename itself. The NULL-pointer cases are rejected
            # before any state is read, so they need no setup.
            target = _download_target(request.config)
            _precondition(raft_env, "cm_hal_Set_HTTP_Download_Url",
                          _json(url=target["url"], filename=target["filename"]))
        result = run(COMPONENT, raft_env, api_name,
                     output_pointer=nulls[0] if nulls else None)
        _verify(result, case_type, expected_status,
                f"pHttpUrl={url_pointer}, pfilename={filename_pointer}")
        if expected_status == 0:
            assert_equal(text_field(result["output"], "url"), target["url"], "stored URL")
            assert_equal(text_field(result["output"], "filename"), target["filename"],
                         "stored filename")


@pytest.mark.feature(name="download_interface")
@pytest.mark.parametrize(
    "case_type, interface, expected_status",
    [
        pytest.param("valid", 0, 0, id="valid-TC001-wan", marks=_case(
            "cm_hal_Set_HTTP_Download_Interface", "valid", 1)),
        pytest.param("valid", 1, 0, id="valid-TC002-erouter", marks=_case(
            "cm_hal_Set_HTTP_Download_Interface", "valid", 2)),
        pytest.param("invalid", 2, -1, id="invalid-TC001-unsupported", marks=_case(
            "cm_hal_Set_HTTP_Download_Interface", "invalid", 1)),
    ],
)
def test_27_cm_hal_Set_HTTP_Download_Interface(
    raft_env, case_type, interface, expected_status,
):
    with _preserved_download_config(raft_env):
        result = _hal(raft_env, "cm_hal_Set_HTTP_Download_Interface",
                      _json(interface=interface))
        _verify(result, case_type, expected_status, f"interface={interface}")
        if expected_status == 0:
            stored = _precondition(raft_env, "cm_hal_Get_HTTP_Download_Interface")
            assert_equal(field(stored["output"], "interface"), interface,
                         "stored interface")


@pytest.mark.feature(name="download_interface")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("cm_hal_Get_HTTP_Download_Interface"))
def test_28_cm_hal_Get_HTTP_Download_Interface(
    raft_env, case_type, output_pointer, expected_status,
):
    interface = INTERFACES["wan"]
    with _preserved_download_config(raft_env):
        if expected_status == 0:
            # A fresh DUT has no interface configured, so the valid case sets one itself.
            # The NULL-pointer case is rejected before any state is read.
            _precondition(raft_env, "cm_hal_Set_HTTP_Download_Interface",
                          _json(interface=interface))
        result = _hal(raft_env, "cm_hal_Get_HTTP_Download_Interface",
                      output_pointer=_pointer(output_pointer))
        _verify(result, case_type, expected_status, f"pinterface={output_pointer}")
        if expected_status == 0:
            assert_equal(field(result["output"], "interface"), interface,
                         "stored interface")


# ---------------------------------------------------------------------------
# Firmware download, status, reboot and factory reset (rows 75-87)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="download")
@pytest.mark.parametrize(
    "case_type, interface, expected_status",
    [
        pytest.param("valid", "wan", 0, id="valid-TC001-wan", marks=_case(
            "cm_hal_HTTP_Download", "valid", 1, pytest.mark.dut_write)),
        pytest.param("valid", "erouter", 0, id="valid-TC002-erouter", marks=_case(
            "cm_hal_HTTP_Download", "valid", 2, pytest.mark.dut_write)),
    ],
)
def test_29_cm_hal_HTTP_Download(
    raft_env, download_target, case_type, interface, expected_status,
):
    # Valid URL, filename and interface configured before the download.
    with _preserved_download_config(raft_env):
        _configure_download(raft_env, _download_fixture(download_target, interface))
        result = _download(raft_env)
        if answered(result):
            # _download has already waited for status 100 after an accepted request, so
            # the next interface case starts only after this transfer finished.
            _verify(result, case_type, expected_status, "download after configuration")
        else:
            # The CLI wait expired while the download was still running on the DUT;
            # the case passes once cm_hal_Get_HTTP_Download_Status reports 100.
            _finish_download(raft_env, result)


@pytest.mark.feature(name="download")
@pytest.mark.parametrize(
    "case_type, interface, expected_status",
    [
        pytest.param("valid", "wan", 0, id="valid-TC001-wan", marks=_case(
            "cm_hal_Get_HTTP_Download_Status", "valid", 1)),
        pytest.param("valid", "erouter", 0, id="valid-TC002-erouter", marks=_case(
            "cm_hal_Get_HTTP_Download_Status", "valid", 2)),
    ],
)
def test_30_cm_hal_Get_HTTP_Download_Status(
    raft_env, download_target, case_type, interface, expected_status,
):
    with _preserved_download_config(raft_env):
        _configure_download(raft_env, _download_fixture(download_target, interface))
        result = _hal(raft_env, "cm_hal_Get_HTTP_Download_Status")
        _verify(result, case_type, expected_status, "query before download start")
        status = field(result["output"], "download_status")
        # The DUT may retain progress from an earlier run or test, so only the
        # documented status domain can be validated here.
        assert status in _DOWNLOAD_STATUS_DOMAIN, (
            f"download status {status} is outside the documented domain")


@pytest.mark.feature(name="reboot")
@pytest.mark.parametrize(
    "case_type, interface, output_pointer, expected_status",
    [
        pytest.param("invalid", "wan", "NULL", -1, id="invalid-TC001-wan", marks=_case(
            "cm_hal_Reboot_Ready", "invalid", 1)),
        pytest.param("invalid", "erouter", "NULL", -1, id="invalid-TC002-erouter",
                     marks=_case("cm_hal_Reboot_Ready", "invalid", 2)),
        pytest.param("valid", "wan", "DEFAULT", 0, id="valid-TC001-wan", marks=_case(
            "cm_hal_Reboot_Ready", "valid", 1, pytest.mark.dut_write)),
        pytest.param("valid", "erouter", "DEFAULT", 0, id="valid-TC002-erouter",
                     marks=_case("cm_hal_Reboot_Ready", "valid", 2, pytest.mark.dut_write)),
    ],
)
def test_31_cm_hal_Reboot_Ready(
    raft_env, download_target, case_type, interface, output_pointer, expected_status,
):
    fixture = _download_fixture(download_target, interface)
    with _preserved_download_config(raft_env):
        if expected_status != 0:
            # NULL pValue is rejected before the upgrade state is looked at; only the
            # interface under test is selected.
            _precondition(raft_env, "cm_hal_Set_HTTP_Download_Interface",
                          _json(interface=fixture["interface"]))
            result = _hal(raft_env, "cm_hal_Reboot_Ready",
                          output_pointer=_pointer(output_pointer))
            _verify(result, case_type, expected_status,
                    f"pValue={output_pointer}, interface={interface}")
            return
        # Reboot readiness is reported after a completed download/installation.
        # pValue 1 = ready for reboot after a successful firmware update.
        _configure_download(raft_env, fixture)
        _precondition_download(raft_env)
        result = _hal(raft_env, "cm_hal_Reboot_Ready",
                      output_pointer=_pointer(output_pointer))
        _verify(result, case_type, expected_status,
                f"pValue={output_pointer}, interface={interface}")
        assert_equal(field(result["output"], "reboot_ready"), 1,
                     "reboot_ready after successful download",
                     "pValue must be 1 (ready to reboot) after download and install")


@pytest.mark.feature(name="reboot")
@pytest.mark.parametrize(
    "case_type, interface, expected_status",
    [
        pytest.param("valid", "wan", 0, id="valid-TC001-wan", marks=_case(
            "cm_hal_HTTP_Download_Reboot_Now", "valid", 1, pytest.mark.dut_write)),
        pytest.param("valid", "erouter", 0, id="valid-TC002-erouter", marks=_case(
            "cm_hal_HTTP_Download_Reboot_Now", "valid", 2, pytest.mark.dut_write)),
    ],
)
def test_32_cm_hal_HTTP_Download_Reboot_Now(
    raft_env, download_target, reboot_recovery, case_type, interface, expected_status,
):
    # Reboot request after a successful upgrade.
    _configure_download(raft_env, _download_fixture(download_target, interface))
    _precondition_download(raft_env)
    ready = _precondition(raft_env, "cm_hal_Reboot_Ready")
    assert_equal(field(ready["output"], "reboot_ready"), 1,
                 "precondition reboot_ready", "system must be ready (1) to reboot")
    # A real HAL reboots the DUT here. Wait for the backend to return before any later
    # test uses it.
    result = _hal_reboot(raft_env, "cm_hal_HTTP_Download_Reboot_Now", reboot_recovery)
    _verify_reboot(result, case_type, expected_status,
                   f"reboot after successful upgrade ({interface})")


@pytest.mark.dut_write
@pytest.mark.feature(name="factory_reset")
@pytest.mark.profile(
    section="cm_hal_FWupdateAndFactoryReset",
    groups=("valid",),
    inputs={"url": "url", "image_name": "image_name"},
    expected={"expected_status": "expected_status"},
)
def test_33_cm_hal_FWupdateAndFactoryReset_valid(
    raft_env, reboot_recovery, factory_reset_recovery, api_name, case_type, url,
    image_name, expected_status,
):
    """Firmware update followed by a factory reset, inputs from the JSON profile."""
    url, image_name = _expand(url), _expand(image_name)
    # A successful factory reset can wipe network/SSH settings or the dispatcher.
    # Recover and reprovision the DUT (factory_reset_recovery hooks) before any later
    # test starts.
    result = _hal_reboot(raft_env, api_name, reboot_recovery,
                         _json(url=url, image_name=image_name),
                         reprovision=factory_reset_recovery,
                         timeout_seconds=DOWNLOAD_CALL_TIMEOUT_SECONDS)
    _verify_reboot(result, case_type, expected_status,
                   f"url={url!r:.60}, image_name={image_name!r:.60}")


@pytest.mark.feature(name="factory_reset")
@pytest.mark.profile(
    section="cm_hal_FWupdateAndFactoryReset",
    groups=("invalid",),
    inputs={"url": "url", "image_name": "image_name"},
    expected={"expected_status": "expected_status"},
)
def test_34_cm_hal_FWupdateAndFactoryReset_invalid(
    raft_env, api_name, case_type, url, image_name, expected_status,
):
    """NULL url / image name are rejected before anything is downloaded or reset."""
    url, image_name = _expand(url), _expand(image_name)
    result = run(COMPONENT, raft_env, api_name, _json(url=url, image_name=image_name))
    _verify(result, case_type, expected_status,
            f"url={url!r:.60}, image_name={image_name!r:.60}")


# ---------------------------------------------------------------------------
# MAC reinitialisation, provisioning and certificate (rows 88-95)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="reinit_mac")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [pytest.param("valid", 0, id="valid-TC001", marks=_case(
        "cm_hal_ReinitMac", "valid", 1, pytest.mark.dut_write))],
)
def test_35_cm_hal_ReinitMac(raft_env, case_type, expected_status):
    result = _hal(raft_env, "cm_hal_ReinitMac")
    _verify(result, case_type, expected_status, "reinitialize the CM MAC layer")


@pytest.mark.feature(name="provisioning")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetProvIpType"))
def test_36_docsis_GetProvIpType(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetProvIpType", case_type, output_pointer, expected_status,
            texts=("prov_ip_type",))


@pytest.mark.feature(name="certificate")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetCert"))
def test_37_docsis_GetCert(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetCert", case_type, output_pointer, expected_status,
            texts=("cert_path",))


@pytest.mark.feature(name="certificate")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_GetCertStatus"))
def test_38_docsis_GetCertStatus(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetCertStatus", case_type, output_pointer, expected_status,
            integers=("cert_status",))


# ---------------------------------------------------------------------------
# Reset counters (rows 96-103)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="reset_count")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_Get_CableModemResetCount"))
def test_39_cm_hal_Get_CableModemResetCount(
    raft_env, case_type, output_pointer, expected_status,
):
    _getter(raft_env, "cm_hal_Get_CableModemResetCount", case_type, output_pointer,
            expected_status, integers=("reset_count",))


@pytest.mark.feature(name="reset_count")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_Get_LocalResetCount"))
def test_40_cm_hal_Get_LocalResetCount(
    raft_env, case_type, output_pointer, expected_status,
):
    _getter(raft_env, "cm_hal_Get_LocalResetCount", case_type, output_pointer,
            expected_status, integers=("reset_count",))


@pytest.mark.feature(name="reset_count")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_Get_DocsisResetCount"))
def test_41_cm_hal_Get_DocsisResetCount(
    raft_env, case_type, output_pointer, expected_status,
):
    _getter(raft_env, "cm_hal_Get_DocsisResetCount", case_type, output_pointer,
            expected_status, integers=("reset_count",))


@pytest.mark.feature(name="reset_count")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_Get_ErouterResetCount"))
def test_42_cm_hal_Get_ErouterResetCount(
    raft_env, case_type, output_pointer, expected_status,
):
    # The workbook expects a non-zero eRouter reset count for the valid case.
    _getter(raft_env, "cm_hal_Get_ErouterResetCount", case_type, output_pointer,
            expected_status, positive=("reset_count",))


# ---------------------------------------------------------------------------
# LED flash (rows 104-106)
# ---------------------------------------------------------------------------

@pytest.mark.dut_write
@pytest.mark.feature(name="led_flash")
@pytest.mark.profile(
    section="cm_hal_HTTP_LED_Flash",
    groups=("valid", "invalid"),
    inputs={"led_flash": "led_flash"},
    expected={"expected_status": "expected_status"},
)
def test_43_cm_hal_HTTP_LED_Flash(raft_env, api_name, case_type, led_flash, expected_status):
    """Enable (1) / disable (0) the download LED flash; always leave it disabled."""
    try:
        result = run(COMPONENT, raft_env, api_name, _json(led_flash=led_flash))
        _verify(result, case_type, expected_status, f"led_flash={led_flash}")
    finally:
        _precondition(raft_env, "cm_hal_HTTP_LED_Flash", _json(led_flash=0))


# ---------------------------------------------------------------------------
# OFDM / OFDMA tables (rows 107-115)
# ---------------------------------------------------------------------------

_TABLE_INVALID = (("NULL", 1), ("NULL_NumberOfEntries", 2))


@pytest.mark.feature(name="ofdm_tables")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("docsis_GetDsOfdmChanTable", invalid=_TABLE_INVALID))
def test_44_docsis_GetDsOfdmChanTable(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetDsOfdmChanTable", case_type, output_pointer,
            expected_status, integers=("entry_count",))


@pytest.mark.feature(name="ofdm_tables")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("docsis_GetUsOfdmaChanTable", invalid=_TABLE_INVALID))
def test_45_docsis_GetUsOfdmaChanTable(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "docsis_GetUsOfdmaChanTable", case_type, output_pointer,
            expected_status, integers=("entry_count",))


@pytest.mark.feature(name="ofdm_tables")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("docsis_GetStatusOfdmaUsTable", invalid=_TABLE_INVALID))
def test_46_docsis_GetStatusOfdmaUsTable(
    raft_env, case_type, output_pointer, expected_status,
):
    _getter(raft_env, "docsis_GetStatusOfdmaUsTable", case_type, output_pointer,
            expected_status, integers=("entry_count",))


# ---------------------------------------------------------------------------
# Low Latency DOCSIS (rows 116-117)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="lld")
@pytest.mark.parametrize(
    "case_type, expected_status",
    [
        pytest.param("valid", 0, id="valid-TC001", marks=_case(
            "docsis_LLDgetEnableStatus", "valid", 1)),
    ],
)
def test_47_docsis_LLDgetEnableStatus(raft_env, case_type, expected_status):
    """Read-only getter (row 117): ENABLE (1) and DISABLE (0) are both valid results.

    cm_hal.h has no setter, so the state cannot be chosen; the case passes when the call
    returns RETURN_OK and reports either value.
    """
    result = _hal(raft_env, "docsis_LLDgetEnableStatus")
    _verify(result, case_type, expected_status, "query LLD enable status")
    state = field(result["output"], "lld_status")
    assert state in (0, 1), f"LLD status {state} is neither ENABLE (1) nor DISABLE (0)"


# ---------------------------------------------------------------------------
# SNMPv3 kickstart (rows 118-128)
# ---------------------------------------------------------------------------

def _kickstart_call(raft_env, api_name, table_pointer, rows, null_row, name_buffer,
                    name_length):
    """Build the kickstart table on the DUT side through the CLI's local-table options."""
    parameters = {}
    for flag, value in (("rows", rows), ("null-row", null_row),
                        ("name-buffer", name_buffer), ("name-length", name_length)):
        if value != "DEFAULT":
            parameters[flag] = value
    return _hal(raft_env, api_name, output_pointer=_pointer(table_pointer),
                parameters=parameters or None)


@pytest.mark.dut_write
@pytest.mark.feature(name="snmpv3")
@pytest.mark.profile(
    section="cm_hal_snmpv3_kickstart_initialize",
    groups=("valid",),
    inputs={"table_pointer": "pKickstart_Table", "rows": "rows", "null_row": "null_row",
            "name_buffer": "name_buffer", "name_length": "name_length"},
    expected={"expected_status": "expected_status"},
)
def test_48_cm_hal_snmpv3_kickstart_initialize_valid(
    raft_env, api_name, case_type, table_pointer, rows, null_row, name_buffer,
    name_length, expected_status,
):
    """Valid kickstart tables with 1, 2, 3, 4 and 5 (maximum) rows (workbook rows 124-128)."""
    result = _kickstart_call(raft_env, api_name, table_pointer, rows, null_row,
                             name_buffer, name_length)
    _verify(result, case_type, expected_status, f"rows={rows}")


@pytest.mark.feature(name="snmpv3")
@pytest.mark.profile(
    section="cm_hal_snmpv3_kickstart_initialize",
    groups=("invalid",),
    inputs={"table_pointer": "pKickstart_Table", "rows": "rows", "null_row": "null_row",
            "name_buffer": "name_buffer", "name_length": "name_length"},
    expected={"expected_status": "expected_status"},
)
def test_49_cm_hal_snmpv3_kickstart_initialize_invalid(
    raft_env, api_name, case_type, table_pointer, rows, null_row, name_buffer,
    name_length, expected_status,
):
    """Rejected kickstart tables (workbook rows 118-123).

    NULL table, more than 5 rows, no rows (n_rows=0), NULL row pointer, NULL
    security_name buffer and zero-length security_name; all must return RETURN_ERR.
    """
    result = _kickstart_call(raft_env, api_name, table_pointer, rows, null_row,
                             name_buffer, name_length)
    _verify(result, case_type, expected_status,
            f"table={table_pointer}, rows={rows}, null_row={null_row}, "
            f"name_buffer={name_buffer}, name_length={name_length}")


# ---------------------------------------------------------------------------
# Energy detection, ReinitMac threshold, diplexer (rows 129-138)
# ---------------------------------------------------------------------------

@pytest.mark.feature(name="energy_detect")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status", _getter_cases("docsis_IsEnergyDetected"))
def test_50_docsis_IsEnergyDetected(raft_env, case_type, output_pointer, expected_status):
    """Rows 129-130: NULL is rejected; a valid call returns RETURN_OK with TRUE or FALSE.

    The value is read from the hardware and cannot be forced through the HAL, so either
    BOOLEAN result is accepted.
    """
    result = _getter(raft_env, "docsis_IsEnergyDetected", case_type, output_pointer,
                     expected_status, integers=("energy_detected",))
    if expected_status == 0:
        detected = field(result["output"], "energy_detected")
        assert detected in (0, 1), f"energy_detected {detected} is not a BOOLEAN"


@pytest.mark.dut_write
@pytest.mark.feature(name="reinit_mac_threshold")
@pytest.mark.profile(
    section="cm_hal_set_ReinitMacThreshold",
    groups=("valid", "invalid"),
    inputs={"value": "value"},
    expected={"expected_status": "expected_status"},
)
def test_51_cm_hal_set_ReinitMacThreshold(
    raft_env, api_name, case_type, value, expected_status,
):
    with _preserved_threshold(raft_env):
        result = run(COMPONENT, raft_env, api_name, _json(value=value))
        _verify(result, case_type, expected_status, f"value={value}")
        if expected_status == 0:
            stored = _precondition(raft_env, "cm_hal_get_ReinitMacThreshold")["output"]
            assert_equal(field(stored, "reinit_mac_threshold"), value,
                         "stored ReinitMac threshold")


@pytest.mark.feature(name="reinit_mac_threshold")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_get_ReinitMacThreshold", extra=(pytest.mark.dut_write,)))
def test_52_cm_hal_get_ReinitMacThreshold(
    raft_env, case_type, output_pointer, expected_status,
):
    if expected_status != 0:
        _getter(raft_env, "cm_hal_get_ReinitMacThreshold", case_type, output_pointer,
                expected_status)
        return
    # The getter must return the threshold that was configured: set it, read it back,
    # and restore the original value afterwards.
    with _preserved_threshold(raft_env):
        _precondition(raft_env, "cm_hal_set_ReinitMacThreshold",
                      _json(value=CONFIGURED_THRESHOLD))
        result = _getter(raft_env, "cm_hal_get_ReinitMacThreshold", case_type,
                         output_pointer, expected_status,
                         integers=("reinit_mac_threshold",))
        assert_equal(field(result["output"], "reinit_mac_threshold"), CONFIGURED_THRESHOLD,
                     "configured ReinitMac threshold")


@pytest.mark.feature(name="diplexer")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_get_DiplexerSettings"))
def test_53_cm_hal_get_DiplexerSettings(raft_env, case_type, output_pointer, expected_status):
    _getter(raft_env, "cm_hal_get_DiplexerSettings", case_type, output_pointer,
            expected_status, integers=("us_diplexer_setting", "ds_diplexer_setting"))


@pytest.mark.feature(name="diplexer")
@pytest.mark.parametrize(
    "case_type, output_pointer, expected_status",
    _getter_cases("cm_hal_Register_DiplexerVariationCallback"))
def test_54_cm_hal_Register_DiplexerVariationCallback(
    raft_env, case_type, output_pointer, expected_status,
):
    # DEFAULT registers the dispatcher's own valid callback; NULL registers none.
    _getter(raft_env, "cm_hal_Register_DiplexerVariationCallback", case_type,
            output_pointer, expected_status)


# ---------------------------------------------------------------------------
# Optional-API rows whose expected result is TBD (workbook rows 104 and 131)
# ---------------------------------------------------------------------------

# (workbook row, HAL API, case type, case id, reason). These rows carry NO explicit skip
# mark: the autouse backend fixture skips them first with "API not provided by deployed
# VL" whenever the deployed VL does not list the API (its VTS_CM_HAS_* flag is undefined,
# as with libcm_mgnt.so). Only a DUT that provides the API reaches the TBD skip below,
# because the workbook defines no expected result for these rows.
_OPTIONAL_API_TBD_ROWS = (
    (104, "cm_hal_HTTP_LED_Flash", "invalid", 1,
     "expected result is TBD; the header documents only RETURN_OK"),
    (131, "cm_hal_set_ReinitMacThreshold", "invalid", 1,
     "expected result is TBD; cm_hal.h documents no valid threshold range"),
)


@pytest.mark.feature(name="optional_api_tbd_rows")
@pytest.mark.parametrize(
    "row, api, case_type, case_id, reason",
    [
        pytest.param(row, api, case_type, case_id, reason,
                     id=f"row{row}-{api}-{case_type}-TC{case_id:03d}",
                     marks=_case(api, case_type, case_id))
        for row, api, case_type, case_id, reason in _OPTIONAL_API_TBD_ROWS
    ],
)
def test_55_cm_optional_api_tbd_rows(row, api, case_type, case_id, reason):
    pytest.skip(f"workbook row {row}: {reason}")


# ---------------------------------------------------------------------------
# Workbook rows without a defined expectation: explicit skips
# ---------------------------------------------------------------------------

# (workbook row, HAL API, case type, case id, reason)
_UNSUPPORTED_ROWS = (
    (45, "docsis_ClearDocsisEventLog", "invalid", 1,
     "the failure to set the log clear entry cannot be produced or observed"),
    (88, "cm_hal_ReinitMac", "invalid", 1,
     "needs fault injection (MAC lock failure)"),
    (116, "docsis_LLDgetEnableStatus", "invalid", 1,
     "needs fault injection (LLD status retrieval failure)"),
)


@pytest.mark.feature(name="unsupported_rows")
@pytest.mark.parametrize(
    "row, api, case_type, case_id, reason",
    [
        pytest.param(
            row, api, case_type, case_id, reason,
            id=f"row{row}-{api}-{case_type}-TC{case_id:03d}",
            marks=[pytest.mark.skip(reason=f"workbook row {row}: {reason}"),
                   pytest.mark.hal_case(api=api, case_type=case_type, case_id=case_id)],
        )
        for row, api, case_type, case_id, reason in _UNSUPPORTED_ROWS
    ],
)
def test_99_cm_unsupported_rows(row, api, case_type, case_id, reason):
    pytest.skip(f"workbook row {row}: {reason}")
