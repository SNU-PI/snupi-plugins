#!/bin/bash

set -e

cd $(dirname ${BASH_SOURCE[0]})/..

# Install codex plugin
codex plugin marketplace add .
codex plugin add snupi-skills@SNUPI

# Install claude plugin
claude plugin marketplace add $(realpath .)
claude plugin install snupi-skills@SNUPI
