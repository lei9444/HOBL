#!/bin/sh
# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

TARGET_PYTHON_VERSION="3.13.17"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --python-version)
            case "${2:-}" in
                3.12.10|3.13.17|3.14.10|3.15.2) TARGET_PYTHON_VERSION="$2" ;;
                *) echo " ERROR - --python-version requires 3.12.10, 3.13.17, 3.14.10 or 3.15.2."; exit 1 ;;
            esac
            shift 2
            ;;
        *) echo " ERROR - Unknown argument: $1"; exit 1 ;;
    esac
done
VENV_NAME=".venv"
if [ "$TARGET_PYTHON_VERSION" != "3.12.10" ]; then VENV_NAME=".venv-$TARGET_PYTHON_VERSION"; fi

# Set BIN_DIR to /Users/Shared/hobl_bin
BIN_DIR="/Users/Shared/hobl_bin"
export SUDO_ASKPASS=$BIN_DIR/get_password.sh
LOG_DIR="/Users/Shared/hobl_data"
LOG_FILE="$LOG_DIR/mac_fast_api_prep.log"
mkdir -p "$LOG_DIR"

log() {
    echo "$1"
    echo "$1" >> "$LOG_FILE"
}

# Helper function for error checking
check_status() {
    if [ $? -ne 0 ]; then
        log " ERROR - $1 failed"
        exit 1
    fi
    log "✓ $1 successful"
}

# Helper function to verify command exists
check_command() {
    if command -v "$1" >/dev/null 2>&1; then
        log "✓ $1 is available"
        return 0
    else
        log " ERROR - $1 is not available"
        return 1
    fi
}

echo "-- mac_fast_api_prep.sh started $(date)" > "$LOG_FILE"
log "-- fast_api prep started"

# Check if BIN_DIR exists
if [ ! -d "$BIN_DIR" ]; then
    log " ERROR - $BIN_DIR does not exist"
    exit 1
fi
log "✓ BIN_DIR exists: $BIN_DIR"

# Installing XCode tools
log "-- Installing XCode tools"
if xcode-select -p >/dev/null 2>&1; then
    log "✓ XCode tools already installed"
else
    xcode-select --install 2>/dev/null || true
    
    # Wait for installation to complete (up to 10 minutes)
    log "Waiting for XCode tools installation to complete..."
    MAX_WAIT=600  # 10 minutes
    ELAPSED=0
    while [ $ELAPSED -lt $MAX_WAIT ]; do
        if xcode-select -p >/dev/null 2>&1; then
            log "✓ XCode tools installation completed"
            break
        fi
        sleep 10
        ELAPSED=$((ELAPSED + 10))
        log "  Still waiting... ($ELAPSED seconds elapsed)"
    done
    
    # Final verification
    if ! xcode-select -p >/dev/null 2>&1; then
        log " ERROR - XCode tools installation did not complete within $MAX_WAIT seconds"
        log "Please install XCode tools manually and re-run this script"
        exit 1
    fi
fi

cd $BIN_DIR || {
    log " ERROR - Failed to change to $BIN_DIR"
    exit 1
}

# Clone repo (or verify it exists)
log "-- Cloning repo"
if [ -d "$BIN_DIR/fastapi" ]; then
    log "✓ FastAPI repo already exists"
    cd $BIN_DIR/fastapi
    git pull origin main 2>/dev/null || true
else
    git clone https://github.com/fastapi/fastapi.git
    check_status "Git clone"
    cd $BIN_DIR/fastapi
fi

log "-- Checkout version 0.162.5"
TARGET_VERSION="0.162.5"

# Ensure tags are available for checkout on existing repos
git fetch --tags --force 2>/dev/null || true

if [ ! -d ".git" ]; then
    log " ERROR - $BIN_DIR/fastapi is not a git repository"
    exit 1
fi

if git rev-parse -q --verify "refs/tags/$TARGET_VERSION" >/dev/null; then
    git checkout "tags/$TARGET_VERSION"
    check_status "Git checkout $TARGET_VERSION"
else
    log " ERROR - FastAPI tag not found: $TARGET_VERSION"
    log "Available matching tags:"
    git tag -l "*${TARGET_VERSION}*" | tail -20
    exit 1
fi

# Install Brew (or verify it exists at default location)
log "-- Installing Brew"
if [ -x /opt/homebrew/bin/brew ]; then
    log "✓ Brew already installed at /opt/homebrew/bin/brew"
else
    export NONINTERACTIVE=1
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    check_status "Brew installation"
fi

# Verify brew is installed at expected location
if [ ! -x /opt/homebrew/bin/brew ]; then
    log " ERROR - Homebrew not found at /opt/homebrew/bin/brew"
    exit 1
fi
log "✓ Homebrew verified at /opt/homebrew/bin/brew"
eval "$(/opt/homebrew/bin/brew shellenv)"

log "-- Installing readline and xz"
brew install readline xz
check_status "readline and xz installation"

log "-- Installing npm"
brew install npm
check_status "npm installation"
check_command "npm" || exit 1

log "-- Installing pyenv"
brew install pyenv pyenv-virtualenv
check_status "pyenv installation"

log "-- Modifying profile"

# Add brew shellenv if not already there
if ! grep -q 'eval "$(/opt/homebrew/bin/brew shellenv)"' ~/.zprofile 2>/dev/null; then
    echo '# brew variables and PATH' >> ~/.zprofile
    echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
    log "✓ Added brew to profile"
else
    log "✓ brew already in profile"
fi

# Add pyenv init if not already there
if ! grep -q "pyenv init" ~/.zprofile 2>/dev/null; then
    echo '# for pyenv and pyenv-virtualenv' >> ~/.zprofile
    echo 'eval "$(pyenv init -)"' >> ~/.zprofile
    echo 'eval "$(pyenv virtualenv-init -)"' >> ~/.zprofile
    log "✓ Added pyenv to profile"
else
    log "✓ pyenv already in profile"
fi

# Source profile to load environment
source ~/.zprofile

# Verify pyenv is available
check_command "pyenv" || exit 1

if ! pyenv versions --bare | grep -qx "$TARGET_PYTHON_VERSION"; then
    if ! pyenv install --list | sed 's/^[[:space:]]*//' | grep -qx "$TARGET_PYTHON_VERSION"; then
        log "-- Refreshing Homebrew pyenv definitions for Python $TARGET_PYTHON_VERSION"
        brew update
        check_status "Homebrew update"
        brew upgrade pyenv
        check_status "pyenv upgrade"
        if ! pyenv install --list | sed 's/^[[:space:]]*//' | grep -qx "$TARGET_PYTHON_VERSION"; then
            log " ERROR - Python $TARGET_PYTHON_VERSION is not available in pyenv after refreshing definitions."
            exit 1
        fi
    fi
    log "-- Installing Python $TARGET_PYTHON_VERSION"
    if [ "$TARGET_PYTHON_VERSION" = "3.15.2" ]; then
        brew install llvm@21
        check_status "Installing LLVM 21 for the Python JIT"
        JIT_PYENV_ROOT="$(pyenv root)"
        check_status "Locating pyenv for the JIT regeneration interpreter"
        if [ ! -d "$JIT_PYENV_ROOT" ]; then
            log " ERROR - pyenv root does not exist: $JIT_PYENV_ROOT"
            exit 1
        fi
        is_jit_regen_python() {
            case "$1" in */shims/*) return 1 ;; esac
            [ -x "$1" ] && "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
        }
        # Direct paths avoid shims for installed but inactive pyenv versions.
        JIT_REGEN_PYTHON="$(
            {
                printf '%s/bin/python3\n' "$JIT_PYENV_ROOT/versions/3.14.10" \
                    "$JIT_PYENV_ROOT/versions/3.13.17" "$JIT_PYENV_ROOT/versions/3.12.10"
                if [ -d "$JIT_PYENV_ROOT/versions" ]; then
                    find "$JIT_PYENV_ROOT/versions" ! -path "$JIT_PYENV_ROOT/versions" -prune \
                        -exec printf '%s/bin/python3\n' {} +
                fi
                printf '%s\n' /opt/homebrew/bin/python3 /usr/bin/python3
            } | while IFS= read -r candidate; do
                if is_jit_regen_python "$candidate"; then
                    printf '%s\n' "$candidate"
                    break
                fi
            done
        )"
        if [ -z "$JIT_REGEN_PYTHON" ]; then
            log "-- Installing Python 3.13.17 for JIT regeneration (without changing pyenv global)"
            pyenv install -s 3.13.17
            check_status "Installing the JIT regeneration interpreter"
            JIT_REGEN_PYTHON="$JIT_PYENV_ROOT/versions/3.13.17/bin/python3"
            if ! is_jit_regen_python "$JIT_REGEN_PYTHON"; then
                log " ERROR - JIT regeneration requires a non-shim Python >= 3.11: $JIT_REGEN_PYTHON"
                exit 1
            fi
        fi
        log "-- JIT regeneration Python: $JIT_REGEN_PYTHON"
        LLVM_PREFIX="$(brew --prefix llvm@21)"
        check_status "Resolving LLVM 21"
        if [ ! -x "$LLVM_PREFIX/bin/clang" ]; then
            log " ERROR - LLVM clang is missing or not executable: $LLVM_PREFIX/bin/clang"
            exit 1
        fi
        MAC_SDKROOT="${SDKROOT:-$(xcrun --show-sdk-path 2>/dev/null || true)}"
        log "-- JIT LLVM: $LLVM_PREFIX; SDKROOT: $MAC_SDKROOT"
        (
            if [ -n "$MAC_SDKROOT" ]; then
                if [ ! -d "$MAC_SDKROOT" ]; then
                    log " ERROR - macOS SDK directory does not exist: $MAC_SDKROOT"
                    exit 1
                fi
                export SDKROOT="$MAC_SDKROOT"
            fi
            PYTHON_FOR_REGEN="$JIT_REGEN_PYTHON" LLVM_TOOLS_INSTALL_DIR="$LLVM_PREFIX" \
                PYTHON_CONFIGURE_OPTS="${PYTHON_CONFIGURE_OPTS:+${PYTHON_CONFIGURE_OPTS} }--enable-experimental-jit=yes-off" \
                pyenv install -s "$TARGET_PYTHON_VERSION"
        )
    else
        pyenv install -s "$TARGET_PYTHON_VERSION"
    fi
    check_status "Python $TARGET_PYTHON_VERSION installation"
else
    log "-- Python $TARGET_PYTHON_VERSION already installed via pyenv; preserving existing install"
fi

log "-- Setting Python version"
pyenv global "$TARGET_PYTHON_VERSION"
check_status "Setting Python global version"
export PYENV_VERSION="$TARGET_PYTHON_VERSION"

# Verify Python version
PYTHON_VERSION=$(python --version 2>&1 | awk '{print $2}')
if [ "$PYTHON_VERSION" != "$TARGET_PYTHON_VERSION" ]; then
    log " ERROR - Python version is $PYTHON_VERSION, expected $TARGET_PYTHON_VERSION"
    pyenv versions
    exit 1
fi
log "✓ Python version confirmed: $PYTHON_VERSION"

PYENV_PYTHON="$(pyenv which python)"
check_status "Resolving Python $TARGET_PYTHON_VERSION"
check_command "$PYENV_PYTHON" || exit 1

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
check_status "Locating scenario resources"
VENV_DIR="$SCRIPT_DIR/$VENV_NAME"
[ ! -L "$VENV_DIR" ]
check_status "Checking scenario venv is not a symbolic link"
"$PYENV_PYTHON" -m venv --clear "$VENV_DIR"
check_status "Creating the scenario venv"
VENV_PYTHON="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"

log "-- Installing dependencies for FastAPI"
cd $BIN_DIR/fastapi || {
    log " ERROR - Failed to change to fastapi directory"
    exit 1
}

# Microsoft-managed devices block direct access to public PyPI (CISO Central Feed
# Services policy). Install through the approved Microsoft package feed proxy instead.
# Same pinned versions are served, so there is no functional or performance change.
PYPI_INDEX_URL="https://packagefeedproxy.microsoft.io/pypi/simple"
export PIP_INDEX_URL="$PYPI_INDEX_URL"
unset PIP_EXTRA_INDEX_URL PIP_FIND_LINKS
log "-- Using approved PyPI feed proxy: $PYPI_INDEX_URL"
"$VENV_PIP" install --index-url "$PYPI_INDEX_URL" "uv==0.12.23"
check_status "Installing uv"

UV="$VENV_DIR/bin/uv"
if [ ! -x "$UV" ] || [ ! -f "uv.lock" ]; then
    log " ERROR - uv or the release uv.lock is missing"
    exit 1
fi
DEPENDENCY_FILE="$SCRIPT_DIR/fast_api_dependencies.txt"
"$UV" export --frozen --offline --no-python-downloads --python "$VENV_PYTHON" --no-dev --group tests --extra all --no-emit-project --format requirements.txt --output-file "$DEPENDENCY_FILE" --quiet
check_status "Exporting the release test dependencies"
"$VENV_PIP" install --index-url "$PYPI_INDEX_URL" --require-hashes -r "$DEPENDENCY_FILE"
check_status "Installing the locked test dependencies"
"$VENV_PIP" install --index-url "$PYPI_INDEX_URL" --no-deps --editable .
check_status "Registering the fixed FastAPI source"

# Final verification
log ""
log "-- Running final verification checks --"
check_command "git" || exit 1
check_command "brew" || exit 1
check_command "npm" || exit 1
check_command "pyenv" || exit 1
check_command "python" || exit 1
check_command "pip" || exit 1

# Verify FastAPI can be imported
"$VENV_PYTHON" -c "import fastapi"
if [ $? -eq 0 ]; then
    log "✓ FastAPI module can be imported"
else
    log " ERROR - FastAPI module cannot be imported"
    exit 1
fi

log ""
log "✓ All checks passed - Machine is ready to run tests"
log "-- fast_api prep completed successfully"
exit 0