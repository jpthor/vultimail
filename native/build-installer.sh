#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/installer"
export BLOOD_CPU=generic
blood pkg fetch
blood check
blood test --frozen
blood test --seeds 2000 --tag generated
blood test --asan --skip-tag generated
blood test --release --skip-tag generated
blood build --release -o "$1"
