#!/bin/bash
# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
set -euo pipefail
trap 'echo " ERROR - WSL prep failed at line $LINENO" >&2' ERR
runner=${1:?runner required}
version=${2:?Python version required}
receipt=${3:?receipt required}
root=${4:-/home/$runner/hobl_fast_api}
[[ $runner =~ ^[a-z_][a-z0-9_-]{0,63}$ && $runner != root ]] || { echo " ERROR - Non-root runner required"; exit 1; }
case "$version" in 3.12.10|3.13.17|3.14.10|3.15.2) ;; *) echo " ERROR - Unsupported Python"; exit 1 ;; esac
[[ $receipt =~ ^fast_api13_wsl[A-Za-z0-9._-]*\.ready$ ]] || { echo " ERROR - Invalid receipt"; exit 1; }
case "$root" in "/home/$runner/hobl_fast_api"|"/home/$runner/hobl_fast_api-"*) ;; *) echo " ERROR - Unsafe WSL workload root"; exit 1 ;; esac
[[ $(id -u) == 0 ]] || { echo " ERROR - Bootstrap must run via wsl.exe -u root"; exit 1; }
if ! id -u "$runner" >/dev/null 2>&1; then
    [[ $runner == hobl ]] || { echo " ERROR - Default distro user does not exist: $runner"; exit 1; }
    useradd -m -s /bin/bash hobl
fi
[[ $(id -u "$runner") != 0 ]] || { echo " ERROR - Workload must never run as root"; exit 1; }
[[ ! -L $root ]] || { echo " ERROR - Symlink workload root refused"; exit 1; }
home_path=$(realpath -e -- "/home/$runner")
case "$home_path" in /mnt/*) echo " ERROR - Windows-mounted home refused"; exit 1 ;; esac
[[ $(stat -f -c %T "$home_path") == ext2/ext3 ]] || { echo " ERROR - Native ext4 home required"; exit 1; }
install -d -o "$runner" -g "$(id -gn "$runner")" -- "$root"
root=$(realpath -e -- "$root")
case "$root" in /mnt/*) echo " ERROR - WSL workload must not use a Windows-mounted path"; exit 1 ;; esac
[[ $(stat -f -c %T "$root") == ext2/ext3 ]] || { echo " ERROR - WSL workload requires native ext4, not drvfs/9p"; exit 1; }
packages=(git curl ca-certificates build-essential zlib1g-dev libbz2-dev libreadline-dev
    libsqlite3-dev libffi-dev liblzma-dev libssl-dev pkg-config xz-utils time openssl)
missing=()
for package in "${packages[@]}"; do
    if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true) != 'install ok installed' ]]; then
        missing+=("$package")
    fi
done
if ((${#missing[@]})); then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends "${missing[@]}"
fi
runuser -u "$runner" -- bash -s -- "$root" "$version" "$receipt" <<'RUNNER'
set -euo pipefail
root=$1 version=$2 receipt=$3
[[ $(id -u) != 0 ]] || { echo " ERROR - Refusing root workload setup"; exit 1; }
export HOME
HOME=$(getent passwd "$(id -un)" | cut -d: -f6)
unset PYTHONHOME PYTHONPATH PIP_EXTRA_INDEX_URL PIP_FIND_LINKS
export PYTHON_JIT=0 PIP_CONFIG_FILE=/dev/null PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_INDEX_URL=https://packagefeedproxy.microsoft.io/pypi/simple
export PIP_CACHE_DIR="$root/cache/pip" UV_CACHE_DIR="$root/cache/uv"
build=
cleanup() {
    code=$?
    trap - EXIT
    if [[ -n $build ]]; then
        case "$build" in "$root"/build-*) rm -rf -- "$build" ;; *) echo " ERROR - Refusing unexpected cleanup path" >&2; code=1 ;; esac
    fi
    if ((code)); then echo " ERROR - WSL workload prep failed ($code)" >&2; fi
    exit "$code"
}
trap cleanup EXIT
mkdir -p "$root/toolchain"
prefix="$root/python-$version"
python="$prefix/bin/python3"
if ! [[ -x $python ]] || ! "$python" -c "import ssl,sqlite3,zlib,sys,sysconfig; cfg = sysconfig.get_config_var('CONFIG_ARGS') or ''; assert sys.version.split()[0] == '$version' and '--enable-optimizations' in cfg and '--with-lto' in cfg and '--enable-shared' not in cfg"; then
    build=$(mktemp -d "$root/build-python-XXXXXXXX")
    ssl_options=()
    ssl_major=$(openssl version | awk '{split($2,v,"."); print v[1]}')
    if [[ $version == 3.12.* || $version == 3.13.* ]] && ((ssl_major >= 4)); then
        ssl="$root/toolchain/openssl-3.5.9"
        if ! [[ -x $ssl/bin/openssl ]] || ! "$ssl/bin/openssl" version | grep -q '^OpenSSL 3\.5\.9 '; then
            curl --fail --location --proto '=https' --retry 3 \
                https://github.com/openssl/openssl/releases/download/openssl-3.5.9/openssl-3.5.9.tar.gz -o "$build/openssl.tar.gz"
            tar -xzf "$build/openssl.tar.gz" -C "$build"
            (
                cd "$build/openssl-3.5.9"
                ./Configure --prefix="$ssl" --libdir=lib shared "-Wl,-rpath,$ssl/lib"
                make -j"$(nproc)"
                make install_sw
            )
        fi
        ssl_options=("--with-openssl=$ssl" "--with-openssl-rpath=$ssl/lib")
    fi
    curl --fail --location --proto '=https' --retry 3 \
        "https://www.python.org/ftp/python/$version/Python-$version.tar.xz" -o "$build/python.tar.xz"
    tar -xf "$build/python.tar.xz" -C "$build"
    (
        cd "$build/Python-$version"
        ./configure --prefix="$prefix" --enable-optimizations --with-lto "${ssl_options[@]}"
        make -j"$(nproc)"
        if [[ -e $prefix || -L $prefix ]]; then
            case "$prefix" in
                "$root/python-$version") rm -rf -- "$prefix" ;;
                *) echo " ERROR - Refusing unexpected Python prefix cleanup: $prefix" >&2; exit 1 ;;
            esac
        fi
        make install
    )
fi
"$python" -c "import ssl,sqlite3,zlib,sys,sysconfig; cfg = sysconfig.get_config_var('CONFIG_ARGS') or ''; assert sys.version.split()[0] == '$version' and '--enable-optimizations' in cfg and '--with-lto' in cfg and '--enable-shared' not in cfg; print(sys.version, ssl.OPENSSL_VERSION, 'pgo=on lto=on shared=off')"
checkout="$root/fastapi"
if [[ ! -d $checkout ]]; then
    git clone --depth 1 --branch 0.162.5 https://github.com/fastapi/fastapi.git "$checkout"
fi
cd "$checkout"
[[ $(git rev-parse HEAD) == 5add7a458d629b07311d48261f696b5ac2bb9a5f ]] || { echo " ERROR - Unexpected FastAPI revision; preserving checkout"; exit 1; }
venv="$root/.venv-$version"
"$python" -m venv --clear "$venv"
"$venv/bin/python" -m pip install --index-url "$PIP_INDEX_URL" uv==0.12.23
"$venv/bin/uv" export --frozen --offline --no-python-downloads --python "$venv/bin/python" \
    --no-dev --group tests --extra all --no-emit-project --format requirements.txt \
    --output-file "$venv/fast_api_dependencies.txt" --quiet
"$venv/bin/python" -m pip install --index-url "$PIP_INDEX_URL" --require-hashes -r "$venv/fast_api_dependencies.txt"
"$venv/bin/python" -m pip install --index-url "$PIP_INDEX_URL" --no-deps --editable .
"$venv/bin/python" -c 'import fastapi,pytest,coverage,uv; from coverage.tracer import CTracer; print(fastapi.__version__,pytest.__version__,coverage.__version__)'
"$venv/bin/uv" --version
printf '%s\n' "$version" > "$venv/$receipt"
echo "WSL prep ready: $venv/$receipt"
RUNNER
