#!/bin/bash

set -e

# Install codex plugin
codex plugin marketplace add SNU-PI/snupi-skills
codex plugin add snupi-skills@SNUPI

# Install claude plugin
claude plugin marketplace add SNU-PI/snupi-skills
claude plugin install snupi-skills@SNUPI
