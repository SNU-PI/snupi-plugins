#!/bin/bash

set -e

# Install codex plugin
codex plugin marketplace add SNU-PI/snupi-plugins
codex plugin add snupi-skills@SNUPI

# Install claude plugin
claude plugin marketplace add SNU-PI/snupi-plugins
claude plugin install snupi-skills@SNUPI
