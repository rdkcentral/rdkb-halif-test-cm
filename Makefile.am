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

# nostdinc keeps the selected BSP include ahead of local include directories.
AM_CPPFLAGS = -I"$(srcdir)/cli" -I"$(srcdir)/dispatcher/include"

noinst_LIBRARIES = libcm_transport.a
libcm_transport_a_SOURCES = dispatcher/src/vl_transport.c
noinst_HEADERS = cli/vl_generic.h dispatcher/include/vl_common.h \
    dispatcher/include/cmhal_apis.h

# This CLI owns its descriptor and main; do not compile the server main into it.
noinst_PROGRAMS = vl_cli
vl_cli_SOURCES = cli/cm_vl_cli.c
vl_cli_CPPFLAGS = $(AM_CPPFLAGS)
vl_cli_LDADD = libcm_transport.a

bin_PROGRAMS = cm_vl
cm_vl_SOURCES = dispatcher/src/cm_vl_main.c \
    dispatcher/src/vl_server.c dispatcher/src/cmhal_apis.c
cm_vl_CPPFLAGS = $(CM_HAL_CPPFLAGS) $(AM_CPPFLAGS) \
    -DVL_SERVER $(CM_SERVER_DEFINITIONS) $(CM_CAPABILITY_DEFINITIONS)
cm_vl_LDADD = libcm_transport.a $(CM_HAL_LIBS)

install-exec-local: vl_cli$(EXEEXT)
	$(MKDIR_P) "$(DESTDIR)$(bindir)"
	$(INSTALL_PROGRAM) vl_cli$(EXEEXT) "$(DESTDIR)$(bindir)/cm_cli$(EXEEXT)"

uninstall-local:
	rm -f "$(DESTDIR)$(bindir)/cm_cli$(EXEEXT)"

# No BSP HAL libraries or internal transport archives are installed.
EXTRA_DIST = LICENSE
