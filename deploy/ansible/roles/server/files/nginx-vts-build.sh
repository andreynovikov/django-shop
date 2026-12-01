#!/bin/sh
# Builds nginx-module-vts as a dynamic module for the nginx of the server, in a throwaway container of the server's
# Debian release (nginx_vts.yml), so that the server needs no compiler. /build holds the sources that the playbook
# downloaded and checked, and gets the module.
#
#   nginx-vts-build.sh <nginx version> <module version> <--with-cc-opt value> <--with-ld-opt value>
#
# --with-compat makes the module load into Debian's nginx, built with it too, from the upstream sources of the same
# version; the compiler and linker options are Debian's, those of nginx -V.
set -eu
nginx_version=$1
module_version=$2
cc_opt=$3
ld_opt=$4

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends gcc make libc6-dev libpcre2-dev zlib1g-dev > /dev/null

mkdir /src
tar -xzf "/build/nginx-$nginx_version.tar.gz" -C /src
tar -xzf "/build/nginx-module-vts-$module_version.tar.gz" -C /src
cd "/src/nginx-$nginx_version"
./configure --with-compat --with-cc-opt="$cc_opt" --with-ld-opt="$ld_opt" \
    --add-dynamic-module="/src/nginx-module-vts-${module_version#v}" > /dev/null
make -s modules
cp objs/ngx_http_vhost_traffic_status_module.so /build/
