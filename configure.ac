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

# Cable Modem (CM) VTS adapter build description. This file is a template:
# copy it to configure.ac (and cm_Makefile.am to Makefile.am) at the cm
# component root, next to cli/ and dispatcher/, then run autoreconf -fi.

AC_PREREQ([2.69])
AC_INIT([rdkb-halif-test-cm], [1.0])
AC_CONFIG_SRCDIR([dispatcher/src/cmhal_apis.c])
AC_CONFIG_AUX_DIR([build-aux])
AM_INIT_AUTOMAKE([foreign subdir-objects -Wall nostdinc])
AC_PROG_CC
AM_PROG_AR
AC_PROG_RANLIB
AC_PROG_INSTALL
AC_CHECK_TOOL([NM], [nm], [:])

CFLAGS="$CFLAGS -std=c11"
AC_MSG_CHECKING([for ISO C11 support])
AC_COMPILE_IFELSE([AC_LANG_SOURCE([[
#if !defined(__STDC_VERSION__) || __STDC_VERSION__ < 201112L
#error ISO C11 is required
#endif
_Static_assert(_Generic(1, int: 1, default: 0), "C11 required");
int main(void) { return 0; }
]])], [AC_MSG_RESULT([yes])],
    [AC_MSG_FAILURE([a compiler supporting -std=c11 is required])])

AC_ARG_VAR([CM_HAL_LIB], [BSP HAL file; takes precedence over CM_HAL_LIBRARY])
AC_ARG_VAR([CM_HAL_LIBRARY], [CMake-compatible alias of CM_HAL_LIB])
AC_ARG_VAR([CM_HAL_INCLUDE_DIR], [directory containing BSP cm_hal.h])
AC_ARG_VAR([CM_HAL_DEFINITIONS], [server-only definitions, separated by semicolons, without -D])
AC_ARG_VAR([CM_HAL_EXTRA_LIBRARIES], [extra HAL dependencies, separated by semicolons])
AC_ARG_VAR([COMMON_LIB], [extra server libraries separated by semicolons, linked after CM_HAL_EXTRA_LIBRARIES])
AC_ARG_VAR([NM_TOOL], [target nm command, optionally with arguments; defaults to NM])

vts_quote () {
    printf '"%s"' "$(printf '%s' "[$]1" | sed 's/[[\\$`"]]/\\&/g')"
}
vts_absolute () {
    (cd "$(dirname "[$]1")" && printf '%s/%s\n' "$PWD" "$(basename "[$]1")")
}
vts_find_library () {
    # gcc -print-file-name ignores -L, so search the -L directories from LDFLAGS
    # first, then the compiler search paths (sysroot, LIBRARY_PATH).
    vts_ldirs=
    for vts_word in $LDFLAGS; do
        case "$vts_word" in
            -L?*) vts_ldirs="$vts_ldirs ${vts_word#-L}" ;;
        esac
    done
    for vts_name in "[$]@"; do
        for vts_ext in so a; do
            for vts_dir in $vts_ldirs; do
                if test -f "$vts_dir/lib$vts_name.$vts_ext"; then
                    vts_absolute "$vts_dir/lib$vts_name.$vts_ext"
                    return 0
                fi
            done
            vts_file=$(eval "$CC $CFLAGS $CPPFLAGS $LDFLAGS -print-file-name=lib$vts_name.$vts_ext" 2>/dev/null)
            if test -f "$vts_file"; then
                vts_absolute "$vts_file"
                return 0
            fi
        done
    done
    return 1
}
# m4 copies everything after a # unchanged, so the sed pattern in this function
# uses single, not doubled, brackets.
vts_find_header () {
    vts_header=[$]1
    shift
    for vts_suffix in "" "[$]@"; do
        vts_include=${vts_suffix:+$vts_suffix/}$vts_header
        vts_path=$(
            printf '#include <%s>\n' "$vts_include" |
                eval "$CC $CPPFLAGS $CFLAGS -E -x c -" 2>/dev/null |
                sed -n 's/^# [0-9][0-9]* "\(.*\)".*/\1/p' |
                while IFS= read -r vts_marker; do
                    case "$vts_marker" in
                        */"$vts_header")
                            if test -f "$vts_marker"; then
                                vts_absolute "$vts_marker"
                                break
                            fi ;;
                    esac
                done
        )
        if test -n "$vts_path"; then
            dirname "$vts_path"
            return 0
        fi
    done
    return 1
}
vts_definitions () (
    IFS=';'
    set -f
    for vts_item in [$]1; do
        test -z "$vts_item" || { vts_quote "-D$vts_item"; printf ' '; }
    done
)
vts_libraries () (
    IFS=';'
    set -f
    for vts_item in [$]1; do
        test -n "$vts_item" || continue
        case "$vts_item" in
            -*) ;;
            */*|*.a|*.so|*.so.*)
                vts_item=$(vts_absolute "$vts_item") || exit 1 ;;
            *) vts_item="-l$vts_item" ;;
        esac
        vts_quote "$vts_item"
        printf ' '
    done
)

# Report whether the selected BSP cm_hal.h declares the given function. Used
# for optional APIs only; the required ones are validated from the HAL exports.
vts_header_declares () {
    {
        printf '%s\n' '#include <stddef.h>' '#include <stdint.h>' '#include <cm_hal.h>'
        printf 'int vts_probe (void)\n{\n    void (*volatile vts_fn) (void) = (void (*) (void)) %s;\n    return vts_fn == NULL;\n}\n' "[$]1"
    } | eval "$CC $CPPFLAGS $CFLAGS $CM_HAL_CPPFLAGS $CM_SERVER_DEFINITIONS -fsyntax-only -x c -" >/dev/null 2>&1
}

test -n "$CM_HAL_INCLUDE_DIR" ||
    CM_HAL_INCLUDE_DIR=$(vts_find_header cm_hal.h cm rdk hal ccsp)
test -n "$CM_HAL_LIB" || CM_HAL_LIB=$CM_HAL_LIBRARY
test -n "$CM_HAL_LIB" ||
    CM_HAL_LIB=$(vts_find_library cm_mgnt cm_hal hal_cm)
AS_IF([test ! -f "$CM_HAL_INCLUDE_DIR/cm_hal.h" ||
       test ! -f "$CM_HAL_LIB"],
    [AC_MSG_ERROR([Cable Modem requires a BSP HAL: set CM_HAL_LIB and CM_HAL_INCLUDE_DIR, or supply toolchain search paths (cm_hal.h; libcm_mgnt, libcm_hal or libhal_cm)])])
CM_HAL_LIB=$(vts_absolute "$CM_HAL_LIB")
CM_HAL_INCLUDE_DIR=$(cd "$CM_HAL_INCLUDE_DIR" && pwd)
CM_HAL_CPPFLAGS="-I$(vts_quote "$CM_HAL_INCLUDE_DIR")"
CM_HAL_LIBS="$(vts_quote "$CM_HAL_LIB") $(vts_libraries "$COMMON_LIB") $(vts_libraries "$CM_HAL_EXTRA_LIBRARIES")"
CM_SERVER_DEFINITIONS=$(vts_definitions "$CM_HAL_DEFINITIONS")

# Inspect the selected HAL, never run firmware or any target executable.
test -n "$NM_TOOL" || NM_TOOL=$NM
AS_IF([test -z "$NM_TOOL" || test "$NM_TOOL" = :],
    [AC_MSG_ERROR([CM HAL export validation requires NM_TOOL or NM])])
vts_library_arg=$(vts_quote "$CM_HAL_LIB")
# GNU nm -D succeeds without listing any symbol for a static archive (it has no
# dynamic symbol table), so the -g fallback would never run. Use -g for .a inputs.
case "$CM_HAL_LIB" in
    *.a) vts_nm_flags="-g" ;;
    *) vts_nm_flags="-D" ;;
esac
vts_exports=$(eval "$NM_TOOL $vts_nm_flags --defined-only $vts_library_arg" 2>/dev/null) ||
    vts_exports=$(eval "$NM_TOOL -g --defined-only $vts_library_arg" 2>/dev/null) ||
    AC_MSG_ERROR([cannot inspect BSP CM HAL exports with NM_TOOL])
vts_export_names=$(printf '%s\n' "$vts_exports" | awk '{print $NF}' | sed 's/@.*//')

# Every HAL API the adapter calls unconditionally. All missing exports are
# reported together instead of surfacing later as link errors.
vts_required_apis="
cm_hal_InitDB docsis_InitDS docsis_InitUS cm_hal_ReinitMac
cm_hal_Get_CableModemResetCount cm_hal_Get_LocalResetCount
cm_hal_Get_DocsisResetCount cm_hal_Get_ErouterResetCount cm_hal_Reboot_Ready
cm_hal_Get_HTTP_Download_Url cm_hal_Set_HTTP_Download_Url
cm_hal_Get_HTTP_Download_Interface cm_hal_Set_HTTP_Download_Interface
cm_hal_Get_HTTP_Download_Status cm_hal_HTTP_Download
cm_hal_HTTP_Download_Reboot_Now cm_hal_FWupdateAndFactoryReset
cm_hal_GetDHCPInfo cm_hal_GetIPv6DHCPInfo cm_hal_GetCPEList cm_hal_GetMarket
cm_hal_snmpv3_kickstart_initialize cm_hal_get_DiplexerSettings
cm_hal_Register_DiplexerVariationCallback
docsis_getCMStatus docsis_GetDOCSISInfo docsis_GetCert docsis_GetCertStatus
docsis_GetProvIpType docsis_GetMddIpModeOverride docsis_SetMddIpModeOverride
docsis_IsEnergyDetected docsis_LLDgetEnableStatus
docsis_GetDocsisEventLogItems docsis_ClearDocsisEventLog
docsis_GetDownFreq docsis_SetStartFreq docsis_GetDSChannel docsis_GetUSChannel
docsis_GetUSChannelId docsis_SetUSChannelId docsis_GetNumOfActiveRxChannels
docsis_GetNumOfActiveTxChannels docsis_GetErrorCodewords
docsis_GetDsOfdmChanTable docsis_GetUsOfdmaChanTable
docsis_GetStatusOfdmaUsTable
"
vts_missing=
for vts_symbol in $vts_required_apis; do
    printf '%s\n' "$vts_export_names" | grep -F -x -e "$vts_symbol" >/dev/null ||
        vts_missing="$vts_missing $vts_symbol"
done
AS_IF([test -n "$vts_missing"],
    [AC_MSG_ERROR([$CM_HAL_LIB does not export:$vts_missing])])

# Vendor HALs do not always export every API declared in cm_hal.h. Each optional
# API is enabled (-D<flag>) only when the HAL exports it and the BSP header
# declares it; otherwise its adapter is omitted and the API is not advertised.
vts_optional_apis="
VTS_CM_HAS_GET_US_STATUS:docsis_GetUsStatus
VTS_CM_HAS_HTTP_LED_FLASH:cm_hal_HTTP_LED_Flash
VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD:cm_hal_set_ReinitMacThreshold
VTS_CM_HAS_GET_REINIT_MAC_THRESHOLD:cm_hal_get_ReinitMacThreshold
"
CM_CAPABILITY_DEFINITIONS=
for vts_optional in $vts_optional_apis; do
    vts_flag=${vts_optional%%:*}
    vts_symbol=${vts_optional#*:}
    AC_MSG_CHECKING([whether the CM HAL provides $vts_symbol])
    if printf '%s\n' "$vts_export_names" | grep -F -x -e "$vts_symbol" >/dev/null &&
            vts_header_declares "$vts_symbol"; then
        CM_CAPABILITY_DEFINITIONS="$CM_CAPABILITY_DEFINITIONS -D$vts_flag"
        AC_MSG_RESULT([yes])
    else
        AC_MSG_RESULT([no (adapter omitted, $vts_flag not defined)])
    fi
done

AC_MSG_NOTICE([CM HAL library: $CM_HAL_LIB])
AC_MSG_NOTICE([CM HAL headers: $CM_HAL_INCLUDE_DIR])
AC_SUBST([CM_HAL_CPPFLAGS])
AC_SUBST([CM_HAL_LIBS])
AC_SUBST([CM_SERVER_DEFINITIONS])
AC_SUBST([CM_CAPABILITY_DEFINITIONS])
AC_CONFIG_FILES([Makefile])
AC_OUTPUT
