#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Read-only capability-gate verifier.
#
# WHY THIS EXISTS
# ---------------
# nm can prove a gate symbol is present. It cannot prove what the function
# returns. A build can carry `T mr_production_clean_enabled` and still answer 0
# (Q17 hit exactly this: a self-labelled production binary whose gate body was
# still `xor eax,eax; ret`). Two completely different capabilities look identical
# under nm, so every gate claim has to be settled by disassembly.
#
# This script reads an ELF and nothing else. It installs nothing, writes nothing
# outside --output, and never touches a privileged path.
#
# USAGE
#   verify-gate-disassembly.sh <elf> <expected-spec> [--output FILE]
#
#   <expected-spec> is a comma-separated list of function=expectation pairs:
#       mr_production_clean_enabled=1
#       mr_xproc_capability_enabled=0
#       mr_crossproc_advise_enabled=unbuildable
#
#   Expectations:
#     1            body must return constant 1
#     0            body must return constant 0
#     unbuildable  the gate cannot be opened by the current manifest; the table
#                  records the observed value but the row never passes silently
#                  as "enabled". Used for gates that need a -D the build system
#                  has no way to pass. See docs/Q18-C-GATE-FORENSICS.md §8.
#
# EXIT
#   0  every row matched its expectation
#   1  at least one row did not match
#   2  usage / tooling problem
#
# The accepted instruction forms are deliberately narrow. Anything else is
# UNKNOWN and fails, because guessing is how the Q17 false "production" reading
# happened in the first place.

set -Eeuo pipefail

elf="${1:-}"
spec="${2:-}"
output=""
shift 2 2>/dev/null || true
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output) output="${2:-}"; shift 2 ;;
    --output=*) output="${1#*=}"; shift ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done

[[ -n "$elf" && -n "$spec" ]] || {
  printf 'usage: %s <elf> <fn=expect[,fn=expect...]> [--output FILE]\n' "${0##*/}" >&2
  exit 2
}
[[ -f "$elf" ]] || { printf 'Not a file: %s\n' "$elf" >&2; exit 2; }
[[ -r "$elf" ]] || { printf 'Not readable: %s\n' "$elf" >&2; exit 2; }
for tool in objdump nm; do
  command -v "$tool" >/dev/null || { printf 'Missing required tool: %s\n' "$tool" >&2; exit 2; }
done

# Classify one gate body. Prints: returns_1 | returns_0 | UNKNOWN:<reason>
#
# Parsing objdump text with bash regexes proved fragile: the mnemonic column is
# separated from the raw bytes by a literal tab, and after stripping the address
# the column layout shifts. Doing the tokenising in Python keeps the classifier
# readable and, more importantly, keeps it from silently matching nothing.
#
# objdump form being parsed:
#     a8de0:	31 c0                	xor    %eax,%eax
# The mnemonic is whatever follows the last run of hex byte pairs.
classify_body() {
  local fn="$1"
  python3 - "$elf" "$fn" <<'PY_CLASSIFY'
import re, subprocess, sys

elf, fn = sys.argv[1], sys.argv[2]
out = subprocess.run(["objdump", "-d", f"--disassemble={fn}", elf],
                     capture_output=True, text=True).stdout

# An instruction line: address, one or more hex byte pairs, then the mnemonic text.
pattern = re.compile(r"^\s*[0-9a-f]+:\s+(?:[0-9a-f]{2}\s+)+\s*(\S.*)$")
insns = []
for line in out.splitlines():
    m = pattern.match(line)
    if m:
        insns.append(" ".join(m.group(1).split()))

if not insns:
    print("UNKNOWN:no-instructions")
    sys.exit()

compact = [i.replace(" ", "") for i in insns]

# A gate must be a LEAF CONSTANT-RETURN function: an optional endbr64, exactly one
# eax assignment (either zero or one), and a ret. Nothing else is allowed.
#
# This whitelist exists because a first version only looked for "xor %eax,%eax
# somewhere before ret", and a conditional like
#     xor %eax,%eax ; test %rdi,%rdi ; setne %al ; ret
# then read as "returns_0" -- even though its return depends entirely on the
# argument. A gate's answer must not depend on anything, so any instruction that
# is not part of the constant-return shape makes the body UNKNOWN, not PASS.
allowed = {"endbr64", "ret", "nop", "xor %eax,%eax", "mov $1,%eax", "mov $0x1,%eax"}
extra = [i for i in insns if i not in allowed]

zeroes_eax = any(i == "xor %eax,%eax" for i in insns)
loads_one = any(i in ("mov $1,%eax", "mov $0x1,%eax") for i in insns)
has_ret = "ret" in insns

if extra:
    print("UNKNOWN:not-a-constant-return (" + "; ".join(extra[:3]) + ")")
elif not has_ret:
    print("UNKNOWN:no-ret")
elif zeroes_eax and not loads_one:
    print("returns_0")
elif loads_one and not zeroes_eax:
    print("returns_1")
elif zeroes_eax and loads_one:
    print("UNKNOWN:sets-both-0-and-1")
else:
    print("UNKNOWN:no-eax-assignment")
PY_CLASSIFY
}

failures=0
rows="$(mktemp)"
trap 'rm -f "$rows"' EXIT

{
  printf 'elf=%s\n' "$elf"
  printf 'sha256=%s\n' "$(sha256sum "$elf" | awk '{print $1}')"
  printf 'size=%s\n' "$(stat -c '%s' "$elf")"
  printf '\n'
  printf '%-36s %-14s %-18s %-8s\n' gate expected observed verdict
  printf '%-36s %-14s %-18s %-8s\n' "----" "--------" "--------" "-------"
} >"$rows"

IFS=',' read -r -a pairs <<<"$spec"
for pair in "${pairs[@]}"; do
  pair="${pair//[[:space:]]/}"
  [[ -n "$pair" ]] || continue
  fn="${pair%%=*}"
  expect="${pair#*=}"
  case "$expect" in
    0|1|unbuildable) ;;
    *) printf 'Bad expectation for %s: %s\n' "$fn" "$expect" >&2; exit 2 ;;
  esac

  observed="$(classify_body "$fn")"
  verdict=FAIL
  case "$expect" in
    1)
      [[ "$observed" == "returns_1" ]] && verdict=PASS
      ;;
    0)
      [[ "$observed" == "returns_0" ]] && verdict=PASS
      ;;
    unbuildable)
      # Records what the binary actually does. It is NOT a pass: the caller must
      # still see that this capability is absent from the shipped artifact.
      case "$observed" in
        returns_0) verdict='ABSENT(expected)' ;;
        *)         verdict='UNEXPECTED-shape' ;;
      esac
      ;;
  esac
  [[ "$verdict" == FAIL ]] && failures=$((failures + 1))
  printf '%-36s %-14s %-18s %-8s\n' "$fn" "$expect" "$observed" "$verdict" >>"$rows"
done

cat "$rows"
if [[ -n "$output" ]]; then
  cp -- "$rows" "$output"
  printf '\nwritten: %s\n' "$output"
fi

if [[ "$failures" -gt 0 ]]; then
  printf '\nGATE VERIFICATION FAILED: %s row(s) did not match.\n' "$failures" >&2
  printf 'A gate that is present but returns the wrong constant is the exact\n' >&2
  printf 'failure nm cannot see. See docs/Q18-C-GATE-FORENSICS.md §6.\n' >&2
  exit 1
fi
printf '\nAll gate rows matched. (unbuildable rows record absence, not enablement.)\n'