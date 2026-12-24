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
#ifndef CM_APIS_H
#define CM_APIS_H
#include <stddef.h>
#include <stdint.h>

/*
 * This header is deliberately self-contained (it does not include cm_hal.h) so
 * the CLI, which never links the HAL, can share the protocol constants with
 * the DUT-side server.
 */
#define CM_VL_MAGIC UINT32_C(0x434d5631) /* "CMV1": Cable Modem VL, protocol version 1 */
#define CM_VL_MAX_PAYLOAD 8192U
/* Default transport deadline; cm_cli --timeout=SECONDS (1..300) overrides it per call. */
#define CM_VL_TIMEOUT_MS 10000
/* Used when CM_VL_SOCKET_PATH is unset/empty and --socket is omitted. */
#define CM_VL_DEFAULT_SOCKET_PATH "/tmp/cm_vl-run.sock"
#define CM_VL_MSG_ACK 2U
#define CM_VL_MSG_REQUEST 3U
#define CM_VL_MSG_RESPONSE 4U
#define CM_VL_REQ_HAL 1U
#define CM_VL_REQ_HAL_JSON 2U

typedef enum {
    CM_VL_OK = 0,
    CM_VL_INVALID_REQUEST = 1,
    CM_VL_HAL_ERROR = 2
} cm_vl_status_t;

/*
 * Wire header: three network-byte-order uint32_t words: magic, type, size.
 * ACK: the same header with type=ACK and size=0.
 * Request payload: HAL request byte (1), followed by a NUL-terminated
 * command string: "--cm-api=NAME [--FIELD=VALUE ...]" or "--list-apis".
 * NAME is the real HAL function name (for example docsis_getCMStatus or
 * cm_hal_Get_HTTP_Download_Url). HAL calls have no API-specific shortcuts.
 * Value-bearing options also accept "--key value". Tokens must not contain
 * whitespace; socket selection is CLI-local and never part of the payload.
 *
 * Flat test options understood by getter-style APIs (see --list-apis for the
 * options each API accepts; "?" marks an optional option):
 *   --output-pointer=BUFFER|DEFAULT|NULL   BUFFER/DEFAULT hand the HAL a valid
 *       server-owned output object; NULL hands it a real NULL pointer.
 *       Multi-pointer APIs add NULL_<param> tokens, for example NULL_FILENAME,
 *       NULL_InstanceNum, NULL_LanMode, NULL_NumberOfEntries.
 *   --buffer-size=N   exact size (1..4096 bytes) of the heap buffer handed to
 *       character-buffer getters, so undersized/oversized buffers can be tested.
 *
 * JSON request payload: request byte (2), API name, newline, and a
 * NUL-terminated JSON object. JSON whitespace is preserved verbatim.
 * Supported JSON schemas (each requires exactly its listed fields):
 *   docsis_SetMddIpModeOverride        {"value": string|null}
 *   docsis_SetUSChannelId              {"index": integer}
 *   docsis_SetStartFreq                {"value": integer}
 *   cm_hal_Set_HTTP_Download_Url       {"url": string|null, "filename": string|null}
 *   cm_hal_Set_HTTP_Download_Interface {"interface": integer}
 *   cm_hal_FWupdateAndFactoryReset     {"url": string|null, "image_name": string|null}
 *   cm_hal_HTTP_LED_Flash              {"led_flash": integer}
 *   cm_hal_set_ReinitMacThreshold      {"value": integer}
 * Optional HAL APIs: docsis_GetUsStatus, cm_hal_HTTP_LED_Flash,
 * cm_hal_set_ReinitMacThreshold and cm_hal_get_ReinitMacThreshold exist only when
 * the build defines VTS_CM_HAS_GET_US_STATUS, VTS_CM_HAS_HTTP_LED_FLASH,
 * VTS_CM_HAS_SET_REINIT_MAC_THRESHOLD and VTS_CM_HAS_GET_REINIT_MAC_THRESHOLD
 * (CMake sets them when the HAL under test provides the symbol). Without its flag
 * an API is not registered, so it is absent from --list-apis and rejected here.
 * Strings carry no escapes or control characters. A JSON null becomes a real
 * local NULL pointer in the server; no pointer or struct ever crosses the wire.
 * Inline document, not a path.
 * API selection, argument validation, and HAL calls belong to the server.
 * Response payload: status byte, followed by NUL-terminated result text
 * ("status: <HAL return code>" then "name: value" lines on success).
 * Exchange: request header, ACK, request payload, response header, ACK,
 * response payload. One request per connection. No pointers/structs on wire.
 */

/* PUBLIC_INTERFACE */
/** Parse a mutable NUL-terminated command and call its typed HAL adapter.
 * Caller owns buffers and serializes calls. Argument pointers are valid only
 * during the synchronous call. Capacity includes the response terminator.
 * Returns VL status; response text includes the HAL return code.
 */
cm_vl_status_t cmhal_dispatch_command(char *command, char *response, size_t capacity);

/* PUBLIC_INTERFACE */
/** Dispatch API-name/newline/JSON text; no paths or pointers cross IPC. */
cm_vl_status_t cmhal_dispatch_json(char *request, char *response, size_t capacity);
#endif
