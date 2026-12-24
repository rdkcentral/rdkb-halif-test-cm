/*
 * If not stated otherwise in this file or this component's LICENSE file the
 * following copyright and licenses apply:
 *
 * Copyright 2026 RDK Management
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
*/
#define _POSIX_C_SOURCE 200809L
#include "cmhal_apis.h"
#include "cm_hal.h"
#include <errno.h>
#include <limits.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/*
 * API names are the real Cable Modem HAL function names, so test cases map 1:1
 * to the HAL specification (cm_hal.h) and the L1 workbook.
 */

/* Typed HAL objects stay here; only text crosses IPC. */
static cm_vl_status_t invalid_request(char *response, size_t capacity,
                                      const char *message)
{
    snprintf(response, capacity, "status: -1\nerror: %s\n", message);
    return CM_VL_INVALID_REQUEST;
}

/* Command adapters own every output object; only bounded text crosses IPC. */
#define BAD_ARGS (-3)
#define NO_MEMORY (-4)
#define ARG_COUNT 16
/* A NULL value is a JSON null: adapters pass it to the HAL as a NULL pointer. */
struct api_args { const char *key[ARG_COUNT]; char *value[ARG_COUNT]; size_t count; };

/* Largest heap buffer a test may request with --buffer-size. */
#define MAX_BUFFER_SIZE 4096
/* Zeroed elements handed to pointer-to-pointer getters (HAL may use or replace them). */
#define CHANNEL_SCRATCH_ENTRIES 64
#define CPE_SCRATCH_ENTRIES 256
#define TABLE_SCRATCH_ENTRIES 32
/* Fixed security name/number buffers used by the SNMPv3 kickstart table. */
#define NAME_BUFFER_SIZE 64
#define KICKSTART_NAME_TEXT "vts_user"
#define KICKSTART_NUMBER_SIZE 16

static int has_key(const struct api_args *a, const char *key)
{
    size_t i;
    for (i = 0; i < a->count; ++i)
        if (!strcmp(a->key[i], key)) return 1;
    return 0;
}

static char *arg(const struct api_args *a, const char *key)
{
    size_t i;
    for (i = 0; i < a->count; ++i)
        if (!strcmp(a->key[i], key)) return a->value[i];
    return NULL;
}

static int number(const struct api_args *a, const char *key, long min, long max, long *out)
{
    const char *p = arg(a, key), *digit = p;
    char *end;
    long value;
    if (!p || !*p) return 0;
    if (*digit == '-' && min < 0) ++digit;
    if (!*digit) return 0;
    for (; *digit; ++digit) if (*digit < '0' || *digit > '9') return 0;
    errno = 0;
    value = strtol(p, &end, 10);
    if (errno || *end || value < min || value > max) return 0;
    *out = value;
    return 1;
}
#define NUM(key, min, max, var) long var; if (!number(a, key, min, max, &var)) return BAD_ARGS

/* Incremental formatter rejects overflow rather than returning truncated data. */
static int append_text(char *out, size_t cap, size_t *used, const char *format, ...)
{
    int n;
    va_list ap;
    if (*used >= cap) return 0;
    va_start(ap, format);
    n = vsnprintf(out + *used, cap - *used, format, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= cap - *used) return 0;
    *used += (size_t)n;
    return 1;
}

/*
 * Optional --output-pointer test token. It selects a real local pointer:
 *   BUFFER | DEFAULT (default)  valid output object owned by the server
 *   NULL                        NULL for the (first) output pointer
 *   API-specific NULL_<param>   NULL for another pointer of a multi-pointer API
 * No address ever crosses IPC.
 */
#define PTR_BUFFER 0
#define PTR_NULL 1
#define PTR_EXTRA 2 /* first API-specific token; the next is PTR_EXTRA + 1 */
#define PTR_BAD (-1)
static const char *const NO_TOKENS[] = {NULL};

static int pointer_choice(const struct api_args *a, const char *const *extra)
{
    const char *mode = arg(a, "output-pointer");
    size_t i;
    if (mode == NULL || !strcmp(mode, "BUFFER") || !strcmp(mode, "DEFAULT"))
        return PTR_BUFFER;
    if (!strcmp(mode, "NULL")) return PTR_NULL;
    for (i = 0; extra && extra[i]; ++i)
        if (!strcmp(mode, extra[i])) return PTR_EXTRA + (int)i;
    return PTR_BAD;
}

/* Optional --buffer-size=N: exact heap buffer size so overflows are detectable. */
static int buffer_size(const struct api_args *a, size_t *size)
{
    long value;
    if (!has_key(a, "buffer-size")) return 1;
    if (!number(a, "buffer-size", 1, MAX_BUFFER_SIZE, &value)) return 0;
    *size = (size_t)value;
    return 1;
}

/* Free a pre-allocated scratch object and any object the HAL substituted for it. */
static void release_objects(void *original, void *returned)
{
    if (returned && returned != original) free(returned);
    free(original);
}

/* Allocate a zeroed caller-owned object unless the test asks for a NULL pointer. */
#define ALLOC_OBJECT(var, choice) \
    do { if ((choice) == PTR_BUFFER && !((var) = calloc(1, sizeof(*(var))))) return NO_MEMORY; } while (0)

/* ----------------------------------------------------------------------- */
/* Initialisation / maintenance calls without arguments                      */
/* ----------------------------------------------------------------------- */
#define NOARG_CALL(fname, hal) \
    static INT fname(const struct api_args *a, char *out, size_t cap) \
    { (void)a; (void)out; (void)cap; return hal(); }

/* COMMAND cm_hal_InitDB| */
NOARG_CALL(call_InitDB, cm_hal_InitDB)
/* COMMAND docsis_InitDS| */
NOARG_CALL(call_InitDS, docsis_InitDS)
/* COMMAND docsis_InitUS| */
NOARG_CALL(call_InitUS, docsis_InitUS)
/* COMMAND docsis_ClearDocsisEventLog| */
NOARG_CALL(call_ClearDocsisEventLog, docsis_ClearDocsisEventLog)
/* COMMAND cm_hal_HTTP_Download| */
NOARG_CALL(call_HTTP_Download, cm_hal_HTTP_Download)
/* COMMAND cm_hal_HTTP_Download_Reboot_Now| */
NOARG_CALL(call_HTTP_Download_Reboot_Now, cm_hal_HTTP_Download_Reboot_Now)
/* COMMAND cm_hal_ReinitMac| */
NOARG_CALL(call_ReinitMac, cm_hal_ReinitMac)

/* ----------------------------------------------------------------------- */
/* Character-buffer getters (guarded heap buffer; --buffer-size resizes it)    */
/* ----------------------------------------------------------------------- */
typedef INT (*string_hal)(CHAR *);

/* The character-buffer HAL getters take no length argument, so a HAL cannot reject a
 * buffer that is too small by itself; it can only write past the end. The buffer is
 * therefore allocated with a guard area behind it: a HAL that writes beyond the
 * requested size stays inside memory owned by this adapter (no heap corruption) and the
 * overrun is detected, so the call is reported as RETURN_ERR ("the HAL needed more room
 * than it was given"). The guard is larger than any documented HAL text field. */
#define STRING_GUARD_SIZE 512
#define STRING_GUARD_BYTE 0xA5

static int string_guard_intact(const unsigned char *block, size_t size)
{
    size_t i;
    for (i = 0; i < STRING_GUARD_SIZE; i++)
        if (block[size + i] != STRING_GUARD_BYTE) return 0;
    return 1;
}

static INT string_getter(string_hal hal, const char *label, size_t default_size,
                         const struct api_args *a, char *out, size_t cap)
{
    size_t size = default_size;
    unsigned char *block = NULL;
    CHAR *buffer = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD || !buffer_size(a, &size)) return BAD_ARGS;
    if (choice == PTR_BUFFER) {
        block = malloc(size + STRING_GUARD_SIZE);
        if (!block) return NO_MEMORY;
        memset(block, 0, size);
        memset(block + size, STRING_GUARD_BYTE, STRING_GUARD_SIZE);
        buffer = (CHAR *)block;
    }
    rc = hal(buffer);
    if (rc == RETURN_OK && buffer) {
        /* Text that reached the guard, or that has no terminator inside the buffer,
         * means the HAL needed more room than the caller provided. */
        if (!string_guard_intact(block, size) || !memchr(buffer, '\0', size))
            rc = RETURN_ERR;
        else
            snprintf(out, cap, "%s: %.*s\n", label, (int)strnlen(buffer, size), buffer);
    }
    free(block);
    return rc;
}

#define STRING_GETTER(fname, hal, label, size) \
    static INT fname(const struct api_args *a, char *out, size_t cap) \
    { return string_getter(hal, label, size, a, out, cap); }

/* COMMAND docsis_getCMStatus|?output-pointer ?buffer-size (HAL needs >= 40 bytes) */
STRING_GETTER(call_getCMStatus, docsis_getCMStatus, "cm_status", 64)
/* COMMAND docsis_GetMddIpModeOverride|?output-pointer ?buffer-size (HAL needs >= 64 bytes) */
STRING_GETTER(call_GetMddIpModeOverride, docsis_GetMddIpModeOverride, "mdd_ip_mode_override", 64)
/* COMMAND cm_hal_GetMarket|?output-pointer ?buffer-size (HAL needs >= 100 bytes) */
STRING_GETTER(call_GetMarket, cm_hal_GetMarket, "market", 100)
/* COMMAND docsis_GetProvIpType|?output-pointer ?buffer-size */
STRING_GETTER(call_GetProvIpType, docsis_GetProvIpType, "prov_ip_type", 64)
/* COMMAND docsis_GetCert|?output-pointer ?buffer-size */
STRING_GETTER(call_GetCert, docsis_GetCert, "cert_path", 256)

/* COMMAND docsis_SetMddIpModeOverride|value ("" clears; JSON null -> NULL) */
static INT call_SetMddIpModeOverride(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    return docsis_SetMddIpModeOverride(arg(a, "value"));
}

/* ----------------------------------------------------------------------- */
/* Scalar getters through a single output pointer                           */
/* ----------------------------------------------------------------------- */
#define ULONG_GETTER(fname, hal, label) \
    static INT fname(const struct api_args *a, char *out, size_t cap) \
    { \
        ULONG value = 0; \
        ULONG *output = &value; \
        INT rc; \
        switch (pointer_choice(a, NO_TOKENS)) { \
        case PTR_BUFFER: break; \
        case PTR_NULL: output = NULL; break; \
        default: return BAD_ARGS; \
        } \
        rc = hal(output); \
        if (rc == RETURN_OK && output != NULL) \
            snprintf(out, cap, label ": %lu\n", (unsigned long)value); \
        return rc; \
    }

/* COMMAND docsis_GetNumOfActiveTxChannels|?output-pointer */
ULONG_GETTER(call_GetNumOfActiveTxChannels, docsis_GetNumOfActiveTxChannels, "active_tx_channels")
/* COMMAND docsis_GetNumOfActiveRxChannels|?output-pointer */
ULONG_GETTER(call_GetNumOfActiveRxChannels, docsis_GetNumOfActiveRxChannels, "active_rx_channels")
/* COMMAND docsis_GetCertStatus|?output-pointer */
ULONG_GETTER(call_GetCertStatus, docsis_GetCertStatus, "cert_status")
/* COMMAND cm_hal_Get_CableModemResetCount|?output-pointer */
ULONG_GETTER(call_Get_CableModemResetCount, cm_hal_Get_CableModemResetCount, "reset_count")
/* COMMAND cm_hal_Get_LocalResetCount|?output-pointer */
ULONG_GETTER(call_Get_LocalResetCount, cm_hal_Get_LocalResetCount, "reset_count")
/* COMMAND cm_hal_Get_DocsisResetCount|?output-pointer */
ULONG_GETTER(call_Get_DocsisResetCount, cm_hal_Get_DocsisResetCount, "reset_count")
/* COMMAND cm_hal_Get_ErouterResetCount|?output-pointer */
ULONG_GETTER(call_Get_ErouterResetCount, cm_hal_Get_ErouterResetCount, "reset_count")
/* COMMAND cm_hal_Reboot_Ready|?output-pointer (1 = ready, 2 = not ready) */
ULONG_GETTER(call_Reboot_Ready, cm_hal_Reboot_Ready, "reboot_ready")
#ifdef VTS_CM_HAS_GET_REINIT_MAC_THRESHOLD
/* COMMAND cm_hal_get_ReinitMacThreshold|?output-pointer */
ULONG_GETTER(call_get_ReinitMacThreshold, cm_hal_get_ReinitMacThreshold, "reinit_mac_threshold")
#endif /* VTS_CM_HAS_GET_REINIT_MAC_THRESHOLD */

/* COMMAND docsis_IsEnergyDetected|?output-pointer */
static INT call_IsEnergyDetected(const struct api_args *a, char *out, size_t cap)
{
    BOOLEAN value = 0;
    BOOLEAN *output = &value;
    INT rc;
    switch (pointer_choice(a, NO_TOKENS)) {
    case PTR_BUFFER: break;
    case PTR_NULL: output = NULL; break;
    default: return BAD_ARGS;
    }
    rc = docsis_IsEnergyDetected(output);
    if (rc == RETURN_OK && output != NULL)
        snprintf(out, cap, "energy_detected: %u\n", (unsigned int)value);
    return rc;
}

/* COMMAND cm_hal_Get_HTTP_Download_Interface|?output-pointer */
static INT call_Get_HTTP_Download_Interface(const struct api_args *a, char *out, size_t cap)
{
    unsigned int value = 0;
    unsigned int *output = &value;
    INT rc;
    switch (pointer_choice(a, NO_TOKENS)) {
    case PTR_BUFFER: break;
    case PTR_NULL: output = NULL; break;
    default: return BAD_ARGS;
    }
    rc = cm_hal_Get_HTTP_Download_Interface(output);
    if (rc == RETURN_OK && output != NULL)
        snprintf(out, cap, "interface: %u\n", value);
    return rc;
}

/* COMMAND cm_hal_Set_HTTP_Download_Interface|interface (0 = wan0, 1 = erouter0) */
static INT call_Set_HTTP_Download_Interface(const struct api_args *a, char *out, size_t cap)
{
    const char *value = arg(a, "interface"), *digit;
    char *end;
    unsigned long interface;
    (void)out; (void)cap;
    if (!value || !*value) return BAD_ARGS;
    for (digit = value; *digit; ++digit)
        if (*digit < '0' || *digit > '9') return BAD_ARGS;
    errno = 0;
    interface = strtoul(value, &end, 10);
    if (errno || *end || interface > UINT_MAX) return BAD_ARGS;
    return cm_hal_Set_HTTP_Download_Interface((unsigned int)interface);
}

/* ----------------------------------------------------------------------- */
/* Caller-allocated structure getters (heap object, or NULL on request)      */
/* ----------------------------------------------------------------------- */
#ifdef VTS_CM_HAS_GET_US_STATUS
/* COMMAND docsis_GetUsStatus|index ?output-pointer */
static INT call_GetUsStatus(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_US_CHANNEL info = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    NUM("index", 0, USHRT_MAX, index);
    if (choice == PTR_BAD) return BAD_ARGS;
    ALLOC_OBJECT(info, choice);
    rc = docsis_GetUsStatus((USHORT)index, info);
    if (rc == RETURN_OK && info)
        snprintf(out, cap, "channel_id: %lu\nfrequency: %.63s\nlock_status: %.63s\n",
                 (unsigned long)info->ChannelID, info->Frequency, info->LockStatus);
    free(info);
    return rc;
}
#endif /* VTS_CM_HAS_GET_US_STATUS */

/* COMMAND docsis_GetDOCSISInfo|?output-pointer */
static INT call_GetDOCSISInfo(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_DOCSIS_INFO info = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    ALLOC_OBJECT(info, choice);
    rc = docsis_GetDOCSISInfo(info);
    if (rc == RETURN_OK && info)
        snprintf(out, cap,
                 "docsis_version: %.63s\ndata_reg_complete: %.63s\n"
                 "max_cpe_allowed: %lu\ncore_version: %.63s\n",
                 info->DOCSISVersion, info->DOCSISDataRegComplete,
                 (unsigned long)info->MaxCpeAllowed, info->CoreVersion);
    free(info);
    return rc;
}

/* COMMAND cm_hal_GetDHCPInfo|?output-pointer */
static INT call_GetDHCPInfo(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_DHCP_INFO info = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    ALLOC_OBJECT(info, choice);
    rc = cm_hal_GetDHCPInfo(info);
    if (rc == RETURN_OK && info)
        snprintf(out, cap,
                 "ip_address: %u.%u.%u.%u\nmac_address: %.63s\n"
                 "docsis_dhcp_status: %.63s\nlease_time_remaining: %lu\n",
                 (unsigned int)info->IPAddress.Dot[0], (unsigned int)info->IPAddress.Dot[1],
                 (unsigned int)info->IPAddress.Dot[2], (unsigned int)info->IPAddress.Dot[3],
                 info->MACAddress, info->DOCSISDHCPStatus,
                 (unsigned long)info->LeaseTimeRemaining);
    free(info);
    return rc;
}

/* COMMAND cm_hal_GetIPv6DHCPInfo|?output-pointer */
static INT call_GetIPv6DHCPInfo(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_IPV6DHCP_INFO info = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    ALLOC_OBJECT(info, choice);
    rc = cm_hal_GetIPv6DHCPInfo(info);
    if (rc == RETURN_OK && info)
        snprintf(out, cap,
                 "ipv6_address: %.39s\nipv6_prefix: %.39s\nipv6_lease_time_remaining: %lu\n",
                 info->IPv6Address, info->IPv6Prefix,
                 (unsigned long)info->IPv6LeaseTimeRemaining);
    free(info);
    return rc;
}

/* COMMAND cm_hal_get_DiplexerSettings|?output-pointer */
static INT call_get_DiplexerSettings(const struct api_args *a, char *out, size_t cap)
{
    CM_DIPLEXER_SETTINGS *settings = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    ALLOC_OBJECT(settings, choice);
    rc = cm_hal_get_DiplexerSettings(settings);
    if (rc == RETURN_OK && settings)
        snprintf(out, cap, "us_diplexer_setting: %u\nds_diplexer_setting: %u\n",
                 (unsigned int)settings->usDiplexerSetting,
                 (unsigned int)settings->dsDiplexerSetting);
    free(settings);
    return rc;
}

/* ----------------------------------------------------------------------- */
/* Pointer-to-pointer getters                                               */
/*                                                                          */
/* The HAL header is ambiguous about who allocates the returned object, so  */
/* a zeroed scratch object is passed in (large enough for the usual entry   */
/* counts). Afterwards both the scratch and any object the HAL substituted  */
/* for it are released. Only the first entry is reported over IPC.          */
/* ----------------------------------------------------------------------- */
/* COMMAND docsis_GetDSChannel|?output-pointer */
static INT call_GetDSChannel(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_DS_CHANNEL original = NULL, list = NULL, *target = &list;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    if (choice == PTR_NULL) target = NULL;
    else {
        original = calloc(CHANNEL_SCRATCH_ENTRIES, sizeof(*original));
        if (!original) return NO_MEMORY;
        list = original;
    }
    rc = docsis_GetDSChannel(target);
    if (rc == RETURN_OK && list)
        snprintf(out, cap, "channel_id: %lu\nfrequency: %.63s\nlock_status: %.63s\n",
                 (unsigned long)list->ChannelID, list->Frequency, list->LockStatus);
    release_objects(original, list);
    return rc;
}

/* COMMAND docsis_GetUSChannel|?output-pointer */
static INT call_GetUSChannel(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_US_CHANNEL original = NULL, list = NULL, *target = &list;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    if (choice == PTR_NULL) target = NULL;
    else {
        original = calloc(CHANNEL_SCRATCH_ENTRIES, sizeof(*original));
        if (!original) return NO_MEMORY;
        list = original;
    }
    rc = docsis_GetUSChannel(target);
    if (rc == RETURN_OK && list)
        snprintf(out, cap, "channel_id: %lu\nfrequency: %.63s\nlock_status: %.63s\n",
                 (unsigned long)list->ChannelID, list->Frequency, list->LockStatus);
    release_objects(original, list);
    return rc;
}

/* COMMAND docsis_GetErrorCodewords|?output-pointer */
static INT call_GetErrorCodewords(const struct api_args *a, char *out, size_t cap)
{
    PCMMGMT_CM_ERROR_CODEWORDS original = NULL, info = NULL, *target = &info;
    int choice = pointer_choice(a, NO_TOKENS);
    INT rc;
    if (choice == PTR_BAD) return BAD_ARGS;
    if (choice == PTR_NULL) target = NULL;
    else {
        original = calloc(1, sizeof(*original));
        if (!original) return NO_MEMORY;
        info = original;
    }
    rc = docsis_GetErrorCodewords(target);
    if (rc == RETURN_OK && info)
        snprintf(out, cap,
                 "unerrored_codewords: %lu\ncorrectable_codewords: %lu\n"
                 "uncorrectable_codewords: %lu\n",
                 (unsigned long)info->UnerroredCodewords,
                 (unsigned long)info->CorrectableCodewords,
                 (unsigned long)info->UncorrectableCodewords);
    release_objects(original, info);
    return rc;
}

/* COMMAND cm_hal_GetCPEList|?lan-mode ?output-pointer (NULL, NULL_InstanceNum, NULL_LanMode) */
static INT call_GetCPEList(const struct api_args *a, char *out, size_t cap)
{
    static const char *const tokens[] = {"NULL_InstanceNum", "NULL_LanMode", NULL};
    PCMMGMT_DML_CPE_LIST original = NULL, list = NULL, *list_out = &list;
    ULONG instances = 0, *instances_out = &instances;
    const char *requested = has_key(a, "lan-mode") ? arg(a, "lan-mode") : "router";
    CHAR *lan_mode = NULL;
    int choice = pointer_choice(a, tokens);
    INT rc;
    size_t used = 0;
    if (choice == PTR_BAD || !requested) return BAD_ARGS;
    if (choice == PTR_NULL) list_out = NULL;
    else if (choice == PTR_EXTRA) instances_out = NULL;
    if (list_out) {
        original = calloc(CPE_SCRATCH_ENTRIES, sizeof(*original));
        if (!original) return NO_MEMORY;
        list = original;
    }
    if (choice != PTR_EXTRA + 1) {
        /* Exactly sized heap copy: over-long LanMode strings stay detectable. */
        lan_mode = malloc(strlen(requested) + 1);
        if (!lan_mode) {
            free(original);
            return NO_MEMORY;
        }
        memcpy(lan_mode, requested, strlen(requested) + 1);
    }
    rc = cm_hal_GetCPEList(list_out, instances_out, lan_mode);
    if (rc == RETURN_OK && instances_out) {
        append_text(out, cap, &used, "cpe_count: %lu\n", (unsigned long)instances);
        if (list && instances > 0)
            append_text(out, cap, &used, "cpe_ip_address: %.31s\ncpe_mac_address: %.31s\n",
                        list->IPAddress, list->MACAddress);
    }
    release_objects(original, list);
    free(lan_mode);
    return rc;
}

/* OFDM / OFDMA tables: pointer to table + entry count; first entry's channel id is reported. */
#define TABLE_ADAPTER(fname, hal, ptype) \
    static INT fname(const struct api_args *a, char *out, size_t cap) \
    { \
        static const char *const tokens[] = {"NULL_NumberOfEntries", NULL}; \
        ptype original = NULL, table = NULL, *table_out = &table; \
        int entries = 0, *entries_out = &entries; \
        int choice = pointer_choice(a, tokens); \
        INT rc; \
        size_t used = 0; \
        if (choice == PTR_BAD) return BAD_ARGS; \
        if (choice == PTR_NULL) table_out = NULL; \
        else if (choice == PTR_EXTRA) entries_out = NULL; \
        if (table_out) { \
            original = calloc(TABLE_SCRATCH_ENTRIES, sizeof(*original)); \
            if (!original) return NO_MEMORY; \
            table = original; \
        } \
        rc = hal(table_out, entries_out); \
        if (rc == RETURN_OK && entries_out) { \
            append_text(out, cap, &used, "entry_count: %d\n", entries); \
            if (table && entries > 0) \
                append_text(out, cap, &used, "channel_id: %u\n", (unsigned int)table->ChannelId); \
        } \
        release_objects(original, table); \
        return rc; \
    }

/* COMMAND docsis_GetDsOfdmChanTable|?output-pointer (NULL, NULL_NumberOfEntries) */
TABLE_ADAPTER(call_GetDsOfdmChanTable, docsis_GetDsOfdmChanTable, PDOCSIF31_CM_DS_OFDM_CHAN)
/* COMMAND docsis_GetUsOfdmaChanTable|?output-pointer (NULL, NULL_NumberOfEntries) */
TABLE_ADAPTER(call_GetUsOfdmaChanTable, docsis_GetUsOfdmaChanTable, PDOCSIF31_CM_US_OFDMA_CHAN)
/* COMMAND docsis_GetStatusOfdmaUsTable|?output-pointer (NULL, NULL_NumberOfEntries) */
TABLE_ADAPTER(call_GetStatusOfdmaUsTable, docsis_GetStatusOfdmaUsTable, PDOCSIF31_CMSTATUSOFDMA_US)

/* ----------------------------------------------------------------------- */
/* HAL calls that return a value (or nothing) instead of RETURN_OK/RETURN_ERR */
/* They are wrapped: the wire status is 0 and the value is printed as text.   */
/* ----------------------------------------------------------------------- */
/* COMMAND docsis_GetUSChannelId| */
static INT call_GetUSChannelId(const struct api_args *a, char *out, size_t cap)
{
    (void)a;
    snprintf(out, cap, "us_channel_id: %u\n", (unsigned int)docsis_GetUSChannelId());
    return RETURN_OK;
}

/* COMMAND docsis_SetUSChannelId|index (void HAL call) */
static INT call_SetUSChannelId(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    NUM("index", INT_MIN, INT_MAX, index);
    docsis_SetUSChannelId((INT)index);
    return RETURN_OK;
}

/* COMMAND docsis_GetDownFreq| */
static INT call_GetDownFreq(const struct api_args *a, char *out, size_t cap)
{
    (void)a;
    snprintf(out, cap, "down_freq: %lu\n", (unsigned long)docsis_GetDownFreq());
    return RETURN_OK;
}

/* COMMAND docsis_SetStartFreq|value (void HAL call; frequency in Hz) */
static INT call_SetStartFreq(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    NUM("value", 0, LONG_MAX, value);
    docsis_SetStartFreq((ULONG)value);
    return RETURN_OK;
}

/* The HAL returns the download status itself (0..100, 4xx, 500), not RETURN_*. */
/* COMMAND cm_hal_Get_HTTP_Download_Status| */
static INT call_Get_HTTP_Download_Status(const struct api_args *a, char *out, size_t cap)
{
    (void)a;
    snprintf(out, cap, "download_status: %d\n", (int)cm_hal_Get_HTTP_Download_Status());
    return RETURN_OK;
}

/* The HAL returns ENABLE (1), DISABLE (0) or RETURN_ERR (-1). */
/* COMMAND docsis_LLDgetEnableStatus| */
static INT call_LLDgetEnableStatus(const struct api_args *a, char *out, size_t cap)
{
    INT value;
    (void)a;
    value = docsis_LLDgetEnableStatus();
    if (value == RETURN_ERR) return RETURN_ERR;
    snprintf(out, cap, "lld_status: %d\n", (int)value);
    return RETURN_OK;
}

/* The HAL returns the number of entries it wrote (never RETURN_*); 0 for bad input. */
/* COMMAND docsis_GetDocsisEventLogItems|len ?output-pointer */
static INT call_GetDocsisEventLogItems(const struct api_args *a, char *out, size_t cap)
{
    CMMGMT_CM_EventLogEntry_t *entries = NULL;
    int choice = pointer_choice(a, NO_TOKENS);
    INT count;
    NUM("len", INT_MIN, MAX_BUFFER_SIZE, len);
    if (choice == PTR_BAD) return BAD_ARGS;
    if (choice == PTR_BUFFER) {
        /* Always allocate at least one element so len <= 0 still sees a valid array. */
        entries = calloc(len > 0 ? (size_t)len : 1U, sizeof(*entries));
        if (!entries) return NO_MEMORY;
    }
    count = docsis_GetDocsisEventLogItems(entries, (INT)len);
    snprintf(out, cap, "event_count: %d\n", (int)count);
    free(entries);
    return RETURN_OK;
}

/* ----------------------------------------------------------------------- */
/* Download / firmware APIs                                                  */
/* ----------------------------------------------------------------------- */
/* COMMAND cm_hal_Set_HTTP_Download_Url|url filename (JSON null -> NULL pointer) */
static INT call_Set_HTTP_Download_Url(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    return cm_hal_Set_HTTP_Download_Url(arg(a, "url"), arg(a, "filename"));
}

/* COMMAND cm_hal_Get_HTTP_Download_Url|?output-pointer ?buffer-size (NULL, NULL_FILENAME) */
static INT call_Get_HTTP_Download_Url(const struct api_args *a, char *out, size_t cap)
{
    static const char *const tokens[] = {"NULL_FILENAME", NULL};
    size_t size = 200; /* the HAL header requires at least 200 bytes per buffer */
    char *url = NULL, *filename = NULL;
    int choice = pointer_choice(a, tokens);
    INT rc;
    if (choice == PTR_BAD || !buffer_size(a, &size)) return BAD_ARGS;
    if (choice != PTR_NULL && !(url = calloc(size, 1))) return NO_MEMORY;
    if (choice != PTR_EXTRA && !(filename = calloc(size, 1))) {
        free(url);
        return NO_MEMORY;
    }
    rc = cm_hal_Get_HTTP_Download_Url(url, filename);
    if (rc == RETURN_OK && url && filename)
        snprintf(out, cap, "url: %.*s\nfilename: %.*s\n",
                 (int)strnlen(url, size), url, (int)strnlen(filename, size), filename);
    free(url);
    free(filename);
    return rc;
}

/* COMMAND cm_hal_FWupdateAndFactoryReset|url image_name (JSON null -> NULL pointer) */
static INT call_FWupdateAndFactoryReset(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    return cm_hal_FWupdateAndFactoryReset(arg(a, "url"), arg(a, "image_name"));
}

#ifdef VTS_CM_HAS_HTTP_LED_FLASH
/* COMMAND cm_hal_HTTP_LED_Flash|led_flash (0 or 1; other values probe invalid input) */
static INT call_HTTP_LED_Flash(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    NUM("led_flash", 0, UCHAR_MAX, led_flash);
    return cm_hal_HTTP_LED_Flash((BOOLEAN)led_flash);
}
#endif /* VTS_CM_HAS_HTTP_LED_FLASH */

#ifdef VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD
/* COMMAND cm_hal_set_ReinitMacThreshold|value */
static INT call_set_ReinitMacThreshold(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    NUM("value", 0, LONG_MAX, value);
    return cm_hal_set_ReinitMacThreshold((ULONG)value);
}
#endif /* VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD */

/* ----------------------------------------------------------------------- */
/* Callback registration and SNMPv3 kickstart                                */
/* ----------------------------------------------------------------------- */
static INT vts_diplexer_callback(CM_DIPLEXER_SETTINGS settings)
{
    (void)settings;
    return RETURN_OK;
}

/* COMMAND cm_hal_Register_DiplexerVariationCallback|?output-pointer (NULL -> NULL callback) */
static INT call_Register_DiplexerVariationCallback(const struct api_args *a, char *out, size_t cap)
{
    (void)out; (void)cap;
    switch (pointer_choice(a, NO_TOKENS)) {
    case PTR_BUFFER: return cm_hal_Register_DiplexerVariationCallback(vts_diplexer_callback);
    case PTR_NULL: return cm_hal_Register_DiplexerVariationCallback(NULL);
    default: return BAD_ARGS;
    }
}

/*
 * COMMAND cm_hal_snmpv3_kickstart_initialize|?output-pointer ?rows ?null-row ?name-buffer ?name-length
 * The table is built locally: `rows` sets n_rows (default 5, at most MAX_KICKSTART_ROWS rows are
 * populated), `null-row=I` leaves kickstart_values[I] NULL, `name-buffer=NULL` clears the first
 * security_name buffer (keeping its length) and `name-length=N` overrides its length.
 */
static INT call_snmpv3_kickstart_initialize(const struct api_args *a, char *out, size_t cap)
{
    snmpv3_kickstart_table_t table;
    snmp_kickstart_row_t rows[MAX_KICKSTART_ROWS];
    UINT8 names[MAX_KICKSTART_ROWS][NAME_BUFFER_SIZE];
    UINT8 numbers[MAX_KICKSTART_ROWS][KICKSTART_NUMBER_SIZE];
    int choice = pointer_choice(a, NO_TOKENS);
    long row_count = MAX_KICKSTART_ROWS, null_row = -1, name_length = -1;
    size_t i, j, populated;
    int clear_name_buffer = 0;
    (void)out; (void)cap;
    if (choice == PTR_BAD) return BAD_ARGS;
    if (has_key(a, "rows") && !number(a, "rows", 0, UINT8_MAX, &row_count)) return BAD_ARGS;
    if (has_key(a, "null-row") && !number(a, "null-row", 0, MAX_KICKSTART_ROWS - 1, &null_row))
        return BAD_ARGS;
    if (has_key(a, "name-length") && !number(a, "name-length", 0, NAME_BUFFER_SIZE, &name_length))
        return BAD_ARGS;
    if (has_key(a, "name-buffer")) {
        const char *value = arg(a, "name-buffer");
        if (!value || strcmp(value, "NULL")) return BAD_ARGS;
        clear_name_buffer = 1;
    }
    memset(&table, 0, sizeof(table));
    memset(rows, 0, sizeof(rows));
    memset(names, 0, sizeof(names));
    memset(numbers, 0, sizeof(numbers));
    table.n_rows = (UINT8)row_count;
    populated = (size_t)row_count < MAX_KICKSTART_ROWS ? (size_t)row_count : MAX_KICKSTART_ROWS;
    for (i = 0; i < populated; ++i) {
        memcpy(names[i], KICKSTART_NAME_TEXT, sizeof(KICKSTART_NAME_TEXT) - 1);
        rows[i].security_name.buffer = names[i];
        rows[i].security_name.length = (USHORT)(sizeof(KICKSTART_NAME_TEXT) - 1);
        for (j = 0; j < KICKSTART_NUMBER_SIZE; ++j)
            numbers[i][j] = (UINT8)(i * KICKSTART_NUMBER_SIZE + j + 1);
        rows[i].security_number.buffer = numbers[i];
        rows[i].security_number.length = KICKSTART_NUMBER_SIZE;
        table.kickstart_values[i] = &rows[i];
    }
    if (null_row >= 0) table.kickstart_values[null_row] = NULL;
    if (populated > 0) {
        if (clear_name_buffer) rows[0].security_name.buffer = NULL;
        if (name_length >= 0) rows[0].security_name.length = (USHORT)name_length;
    }
    return cm_hal_snmpv3_kickstart_initialize(choice == PTR_NULL ? NULL : &table);
}

/* ----------------------------------------------------------------------- */
/* Registry: required keys and ?optional keys                                */
/* ----------------------------------------------------------------------- */
struct api_entry {
    const char *name;
    const char *options;
    INT (*call)(const struct api_args *, char *, size_t);
};
static const struct api_entry api_entries[] = {
    {"cm_hal_InitDB", "", call_InitDB},
    {"docsis_InitDS", "", call_InitDS},
    {"docsis_InitUS", "", call_InitUS},
    {"docsis_getCMStatus", "?output-pointer ?buffer-size", call_getCMStatus},
    {"docsis_GetDSChannel", "?output-pointer", call_GetDSChannel},
#ifdef VTS_CM_HAS_GET_US_STATUS
    {"docsis_GetUsStatus", "index ?output-pointer", call_GetUsStatus},
#endif
    {"docsis_GetUSChannel", "?output-pointer", call_GetUSChannel},
    {"docsis_GetDOCSISInfo", "?output-pointer", call_GetDOCSISInfo},
    {"docsis_GetNumOfActiveTxChannels", "?output-pointer", call_GetNumOfActiveTxChannels},
    {"docsis_GetNumOfActiveRxChannels", "?output-pointer", call_GetNumOfActiveRxChannels},
    {"docsis_GetErrorCodewords", "?output-pointer", call_GetErrorCodewords},
    {"docsis_GetMddIpModeOverride", "?output-pointer ?buffer-size", call_GetMddIpModeOverride},
    {"docsis_SetMddIpModeOverride", "value", call_SetMddIpModeOverride},
    {"docsis_GetUSChannelId", "", call_GetUSChannelId},
    {"docsis_SetUSChannelId", "index", call_SetUSChannelId},
    {"docsis_GetDownFreq", "", call_GetDownFreq},
    {"docsis_SetStartFreq", "value", call_SetStartFreq},
    {"docsis_GetDocsisEventLogItems", "len ?output-pointer", call_GetDocsisEventLogItems},
    {"docsis_ClearDocsisEventLog", "", call_ClearDocsisEventLog},
    {"cm_hal_GetDHCPInfo", "?output-pointer", call_GetDHCPInfo},
    {"cm_hal_GetIPv6DHCPInfo", "?output-pointer", call_GetIPv6DHCPInfo},
    {"cm_hal_GetCPEList", "?lan-mode ?output-pointer", call_GetCPEList},
    {"cm_hal_GetMarket", "?output-pointer ?buffer-size", call_GetMarket},
    {"cm_hal_Set_HTTP_Download_Url", "url filename", call_Set_HTTP_Download_Url},
    {"cm_hal_Get_HTTP_Download_Url", "?output-pointer ?buffer-size", call_Get_HTTP_Download_Url},
    {"cm_hal_Set_HTTP_Download_Interface", "interface", call_Set_HTTP_Download_Interface},
    {"cm_hal_Get_HTTP_Download_Interface", "?output-pointer", call_Get_HTTP_Download_Interface},
    {"cm_hal_HTTP_Download", "", call_HTTP_Download},
    {"cm_hal_Get_HTTP_Download_Status", "", call_Get_HTTP_Download_Status},
    {"cm_hal_Reboot_Ready", "?output-pointer", call_Reboot_Ready},
    {"cm_hal_HTTP_Download_Reboot_Now", "", call_HTTP_Download_Reboot_Now},
    {"cm_hal_FWupdateAndFactoryReset", "url image_name", call_FWupdateAndFactoryReset},
    {"cm_hal_ReinitMac", "", call_ReinitMac},
    {"docsis_GetProvIpType", "?output-pointer ?buffer-size", call_GetProvIpType},
    {"docsis_GetCert", "?output-pointer ?buffer-size", call_GetCert},
    {"docsis_GetCertStatus", "?output-pointer", call_GetCertStatus},
    {"cm_hal_Get_CableModemResetCount", "?output-pointer", call_Get_CableModemResetCount},
    {"cm_hal_Get_LocalResetCount", "?output-pointer", call_Get_LocalResetCount},
    {"cm_hal_Get_DocsisResetCount", "?output-pointer", call_Get_DocsisResetCount},
    {"cm_hal_Get_ErouterResetCount", "?output-pointer", call_Get_ErouterResetCount},
#ifdef VTS_CM_HAS_HTTP_LED_FLASH
    {"cm_hal_HTTP_LED_Flash", "led_flash", call_HTTP_LED_Flash},
#endif
    {"docsis_GetDsOfdmChanTable", "?output-pointer", call_GetDsOfdmChanTable},
    {"docsis_GetUsOfdmaChanTable", "?output-pointer", call_GetUsOfdmaChanTable},
    {"docsis_GetStatusOfdmaUsTable", "?output-pointer", call_GetStatusOfdmaUsTable},
    {"docsis_LLDgetEnableStatus", "", call_LLDgetEnableStatus},
    {"cm_hal_snmpv3_kickstart_initialize",
     "?output-pointer ?rows ?null-row ?name-buffer ?name-length", call_snmpv3_kickstart_initialize},
    {"docsis_IsEnergyDetected", "?output-pointer", call_IsEnergyDetected},
#ifdef VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD
    {"cm_hal_set_ReinitMacThreshold", "value", call_set_ReinitMacThreshold},
#endif
#ifdef VTS_CM_HAS_GET_REINIT_MAC_THRESHOLD
    {"cm_hal_get_ReinitMacThreshold", "?output-pointer", call_get_ReinitMacThreshold},
#endif
    {"cm_hal_get_DiplexerSettings", "?output-pointer", call_get_DiplexerSettings},
    {"cm_hal_Register_DiplexerVariationCallback", "?output-pointer",
     call_Register_DiplexerVariationCallback},
};

/* Validate required and optional fields independently of their argv order. */
static int valid_options(const struct api_entry *entry, const struct api_args *a)
{
    const char *cursor = entry->options;
    size_t matched = 0;
    while (*cursor) {
        const char *key;
        size_t length, i;
        int optional = *cursor == '?';
        int found = 0;
        if (optional) ++cursor;
        key = cursor;
        while (*cursor && *cursor != ' ') ++cursor;
        length = (size_t)(cursor - key);
        for (i = 0; i < a->count; ++i) {
            if (strlen(a->key[i]) == length && !strncmp(a->key[i], key, length)) {
                found = 1; ++matched; break;
            }
        }
        if (!optional && !found) return 0;
        while (*cursor == ' ') ++cursor;
    }
    return matched == a->count;
}

static cm_vl_status_t format_api_result(INT rc, const char *result,
                                        char *response, size_t cap)
{
    size_t used = 0;
    if (rc == BAD_ARGS) return invalid_request(response, cap, "invalid argument value");
    if (rc == NO_MEMORY) {
        snprintf(response, cap, "status: -1\nerror: out of memory\n");
        return CM_VL_HAL_ERROR;
    }
    /* Non-zero HAL codes (-1, ...) are reported verbatim in "status:". */
    if (!append_text(response, cap, &used, "status: %d\n", rc) ||
        (rc == RETURN_OK && !append_text(response, cap, &used, "%s", result)) ||
        (rc != RETURN_OK && !append_text(response, cap, &used, "error: HAL operation failed\n"))) {
        snprintf(response, cap, "status: -1\nerror: response too large\n");
        return CM_VL_HAL_ERROR;
    }
    return rc == RETURN_OK ? CM_VL_OK : CM_VL_HAL_ERROR;
}

/* The frame owns this mutable command buffer for the duration of dispatch. */
cm_vl_status_t cmhal_dispatch_command(char *command, char *response, size_t cap)
{
    struct api_args args = {0};
    const char *name = NULL;
    char *save = NULL, *token;
    const struct api_entry *entry = NULL;
    size_t i, used = 0;
    INT rc;
    char result[CM_VL_MAX_PAYLOAD] = {0};
    if (!response || cap == 0) return CM_VL_INVALID_REQUEST;
    if (!command) return invalid_request(response, cap, "missing command");
    token = strtok_r(command, " \t\r\n", &save);
    while (token) {
        char *key;
        char *value;
        char *equals;

        if (strcmp(token, "--list-apis") == 0) {
            if (name)
                return invalid_request(response, cap, "multiple commands");
            name = "list";
        } else {
            /* All HAL APIs use the same --cm-api selector. */
            if (strncmp(token, "--", 2) != 0 || !token[2])
                return invalid_request(response, cap,
                                       "expected --key=value or --key value");

            key = token + 2;
            equals = strchr(key, '=');
            if (equals) {
                *equals = 0;
                value = equals + 1;
            } else {
                value = strtok_r(NULL, " \t\r\n", &save);
            }

            if (!value || !*value || strncmp(value, "--", 2) == 0)
                return invalid_request(response, cap, "missing option value");

            if (strcmp(key, "cm-api") == 0) {
                if (name)
                    return invalid_request(response, cap, "multiple commands");
                name = value;
            } else {
                if (!*key || args.count == ARG_COUNT || has_key(&args, key))
                    return invalid_request(response, cap,
                                           "duplicate or excessive options");
                args.key[args.count] = key;
                args.value[args.count] = value;
                ++args.count;
            }
        }
        token = strtok_r(NULL, " \t\r\n", &save);
    }
    if (!name)
        return invalid_request(response, cap, "missing API selector");
    if (!strcmp(name, "list")) {
        if (args.count) return invalid_request(response, cap, "list takes no arguments");
        if (!append_text(response, cap, &used, "status: 0\n")) return CM_VL_HAL_ERROR;
        for (i = 0; i < sizeof(api_entries) / sizeof(api_entries[0]); ++i)
            if (!append_text(response, cap, &used, "api: %s options: %s\n",
                             api_entries[i].name, api_entries[i].options)) {
                snprintf(response, cap, "status: -1\nerror: response too large\n");
                return CM_VL_HAL_ERROR;
            }
        return CM_VL_OK;
    }

    for (i = 0; i < sizeof(api_entries) / sizeof(api_entries[0]); ++i)
        if (!strcmp(name, api_entries[i].name)) { entry = &api_entries[i]; break; }
    if (!entry) return invalid_request(response, cap, "unknown or disabled API; use --list-apis");
    if (!valid_options(entry, &args))
        return invalid_request(response, cap,
            "missing required or unknown API options; use --list-apis");
    rc = entry->call(&args, result, sizeof(result));
    return format_api_result(rc, result, response, cap);
}

/*
 * Deliberately narrow JSON schema: API-specific literal keys with integer,
 * string, or null (string fields only) values. No nested objects, booleans,
 * arrays, or extra fields, and strings carry no escapes or control characters.
 * Parse the entire document before invoking any HAL operation.
 */
struct json_field { const char *key; char type; /* 'i' integer, 's' string|null */ };

static char *json_space(char *cursor)
{
    return cursor + strspn(cursor, " \t\r\n");
}

static int parse_json(char *json, struct api_args *args,
                      const struct json_field *fields, size_t count)
{
    char *cursor = json_space(json);
    size_t i;
    if (!count || count > ARG_COUNT || *cursor != '{') return 0;
    ++cursor;
    for (i = 0; i < count; ++i) {
        char *key, *end, *value = NULL, *terminate = NULL;
        size_t k;
        int separator;
        cursor = json_space(cursor);
        if (*cursor != '"') return 0;
        key = ++cursor;
        end = strchr(cursor, '"');
        if (!end) return 0;
        *end = 0;
        cursor = json_space(end + 1);
        for (k = 0; k < count; ++k)
            if (!strcmp(key, fields[k].key)) break;
        if (k == count || has_key(args, fields[k].key)) return 0;
        if (*cursor != ':') return 0;
        cursor = json_space(cursor + 1);
        if (fields[k].type == 's') {
            if (!strncmp(cursor, "null", 4)) {
                cursor += 4; /* value stays NULL: a real NULL pointer for the HAL */
            } else {
                char *p;
                if (*cursor != '"') return 0;
                value = ++cursor;
                end = strchr(cursor, '"');
                if (!end) return 0;
                for (p = value; p < end; ++p)
                    if (*p == '\\' || (unsigned char)*p < 0x20) return 0;
                *end = 0;
                cursor = end + 1;
            }
        } else {
            value = cursor;
            if (*cursor == '-') ++cursor;
            if (*cursor < '0' || *cursor > '9') return 0;
            /* JSON forbids leading zeroes; values such as 01 fail at delimiter. */
            if (*cursor == '0') ++cursor;
            else while (*cursor >= '0' && *cursor <= '9') ++cursor;
            terminate = cursor;
        }
        cursor = json_space(cursor);
        separator = *cursor;
        if (separator != (i + 1 == count ? '}' : ',')) return 0;
        if (terminate) {
            /* Normalize JSON negative zero before existing numeric validation. */
            if (value[0] == '-' && value[1] == '0' && terminate - value == 2) ++value;
            *terminate = 0;
        }
        args->key[args->count] = fields[k].key;
        args->value[args->count++] = value;
        ++cursor;
    }
    return *json_space(cursor) == 0;
}

struct json_api {
    const char *name;
    const struct json_field *fields;
    size_t count;
    INT (*call)(const struct api_args *, char *, size_t);
    const char *error;
};
static const struct json_field value_string_fields[] = {{"value", 's'}};
static const struct json_field value_integer_fields[] = {{"value", 'i'}};
static const struct json_field index_fields[] = {{"index", 'i'}};
static const struct json_field url_filename_fields[] = {{"url", 's'}, {"filename", 's'}};
static const struct json_field url_image_fields[] = {{"url", 's'}, {"image_name", 's'}};
static const struct json_field interface_fields[] = {{"interface", 'i'}};
#ifdef VTS_CM_HAS_HTTP_LED_FLASH
static const struct json_field led_flash_fields[] = {{"led_flash", 'i'}};
#endif /* VTS_CM_HAS_HTTP_LED_FLASH */
static const struct json_api json_apis[] = {
    {"docsis_SetMddIpModeOverride", value_string_fields, 1, call_SetMddIpModeOverride,
     "expected JSON string-or-null field value"},
    {"docsis_SetUSChannelId", index_fields, 1, call_SetUSChannelId,
     "expected JSON integer field index"},
    {"docsis_SetStartFreq", value_integer_fields, 1, call_SetStartFreq,
     "expected JSON integer field value"},
    {"cm_hal_Set_HTTP_Download_Url", url_filename_fields, 2, call_Set_HTTP_Download_Url,
     "expected JSON string-or-null fields url, filename"},
    {"cm_hal_Set_HTTP_Download_Interface", interface_fields, 1, call_Set_HTTP_Download_Interface,
     "expected JSON integer field interface"},
    {"cm_hal_FWupdateAndFactoryReset", url_image_fields, 2, call_FWupdateAndFactoryReset,
     "expected JSON string-or-null fields url, image_name"},
#ifdef VTS_CM_HAS_HTTP_LED_FLASH
    {"cm_hal_HTTP_LED_Flash", led_flash_fields, 1, call_HTTP_LED_Flash,
     "expected JSON integer field led_flash"},
#endif /* VTS_CM_HAS_HTTP_LED_FLASH */
#ifdef VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD
    {"cm_hal_set_ReinitMacThreshold", value_integer_fields, 1, call_set_ReinitMacThreshold,
     "expected JSON integer field value"},
#endif /* VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD */
};

/* PUBLIC_INTERFACE */
cm_vl_status_t cmhal_dispatch_json(char *request, char *response, size_t cap)
{
    struct api_args args = {0};
    char result[CM_VL_MAX_PAYLOAD] = {0};
    char *json;
    size_t i;
    INT rc;
    if (!response || cap == 0) return CM_VL_INVALID_REQUEST;
    if (!request || !(json = strchr(request, '\n')))
        return invalid_request(response, cap, "missing JSON API envelope");
    *json++ = 0;
    for (i = 0; i < sizeof(json_apis) / sizeof(json_apis[0]); ++i) {
        const struct json_api *api = &json_apis[i];
        if (strcmp(request, api->name)) continue;
        if (!parse_json(json, &args, api->fields, api->count))
            return invalid_request(response, cap, api->error);
        rc = api->call(&args, result, sizeof(result));
        return format_api_result(rc, result, response, cap);
    }
    return invalid_request(response, cap,
        "JSON is supported only for the cm_hal/docsis setter APIs; use --list-apis");
}
