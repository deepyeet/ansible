#!/usr/bin/env bash
# verify-toolchain [--emulator] [--docker]
# Versions + hello builds for C/CMake, Go, Rust, Java 17+21, Node, Python.
# --emulator: headless AVD boot (KVM), wait for sys.boot_completed,
#             screenshot to ~/emulator-boot.png, then shut down.
# --docker:   docker run --rm hello-world (pulls image).
set -u
set -o pipefail
export ANDROID_HOME="${ANDROID_HOME:-/opt/android-sdk}"
export PATH="$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:/usr/local/go/bin:$HOME/.cargo/bin:$PATH"
fail=0
check() { local name="$1"; echo "== $name"; shift; "$@" 2>&1 | head -3 || { echo "FAIL: $name"; fail=1; }; }

echo "--- versions ---"
check gcc gcc --version
check clang clang --version
check cmake cmake --version
check ninja ninja --version
check git git --version
check gh gh --version
check python3 python3 --version
check uv uv --version
check node node --version
check npm npm --version
check pnpm pnpm --version
check go go version
check rustc rustc --version
check cargo cargo --version
check java21 /usr/lib/jvm/java-21-openjdk-amd64/bin/java -version
check java17 /usr/lib/jvm/java-17-openjdk-amd64/bin/java -version
check docker docker --version
check chrome google-chrome-stable --version
check adb adb --version
check emulator emulator -version
check jq jq --version
check rg rg --version
check fd fd --version
check bat bat --version
check tmux tmux -V
check nvim nvim --version
ls -l /dev/kvm || { echo "FAIL: /dev/kvm missing"; fail=1; }
df -h / | tail -1
du -sh "$ANDROID_HOME" /usr/local/go "$HOME/.cargo" 2>/dev/null

echo "--- hello builds ---"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT; cd "$work" || exit 1

cat > hello.c <<'EOF'
#include <stdio.h>
int main(void){ puts("hello C"); return 0; }
EOF
cat > CMakeLists.txt <<'EOF'
cmake_minimum_required(VERSION 3.16)
project(hello C)
add_executable(hello hello.c)
EOF
cmake -G Ninja -B build -S . >/dev/null && cmake --build build >/dev/null \
  && ./build/hello && clang -o hello-clang hello.c && ./hello-clang \
  || { echo "FAIL: C/cmake/clang"; fail=1; }

mkdir gohello && cd gohello
cat > main.go <<'EOF'
package main
import "fmt"
func main(){ fmt.Println("hello Go") }
EOF
go mod init hello >/dev/null 2>&1; go run . || { echo "FAIL: Go"; fail=1; }
cd "$work"

cargo new --quiet rusthello && (cd rusthello && cargo run --quiet) \
  || { echo "FAIL: Rust"; fail=1; }

cat > Hello.java <<'EOF'
public class Hello { public static void main(String[] a){ System.out.println("hello Java"); } }
EOF
for j in 17 21; do
  /usr/lib/jvm/java-$j-openjdk-amd64/bin/javac Hello.java \
    && /usr/lib/jvm/java-$j-openjdk-amd64/bin/java Hello \
    || { echo "FAIL: Java $j"; fail=1; }
done

echo 'console.log("hello Node")' > hello.js
node hello.js || { echo "FAIL: Node"; fail=1; }

python3 -m venv venv && ./venv/bin/python -c 'print("hello Python venv")' \
  && uv run --no-project --python "$(command -v python3)" python -c 'print("hello uv")' \
  || { echo "FAIL: Python/uv"; fail=1; }

for arg in "$@"; do
  case "$arg" in
    --docker)
      docker run --rm hello-world | head -5 || { echo "FAIL: docker"; fail=1; } ;;
    --emulator)
      echo "--- emulator headless boot ---"
      avd="${ANDROID_AVD:-muse_api35}"
      emulator -avd "$avd" -no-window -no-audio -no-boot-anim \
        -gpu swiftshader_indirect -accel on >"$HOME/emulator.log" 2>&1 &
      emu_pid=$!
      adb wait-for-device
      booted=""
      for _ in $(seq 1 60); do
        if [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; then
          booted=1; break
        fi
        sleep 5
      done
      if [ -n "$booted" ]; then
        echo "boot_completed=1"
        adb shell getprop ro.build.version.release
        adb exec-out screencap -p > "$HOME/emulator-boot.png"
        ls -l "$HOME/emulator-boot.png"
      else
        echo "FAIL: emulator did not boot in 300s; see ~/emulator.log"; fail=1
        tail -30 "$HOME/emulator.log"
      fi
      adb emu kill 2>/dev/null; wait "$emu_pid" 2>/dev/null ;;
  esac
done

[ "$fail" -eq 0 ] && echo "ALL CHECKS PASSED" || echo "SOME CHECKS FAILED"
exit "$fail"
