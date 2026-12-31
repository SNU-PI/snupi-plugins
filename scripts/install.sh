#!/bin/bash

set -e

codex plugin marketplace add SNU-PI/snupi-plugins
codex plugin add snupi-infra@SNUPI
codex plugin add snupi-mlxp@SNUPI
codex plugin add snupi-research@SNUPI
codex plugin add snupi-paperhub@SNUPI

claude plugin marketplace add SNU-PI/snupi-plugins
claude plugin install snupi-infra@SNUPI
claude plugin install snupi-mlxp@SNUPI
claude plugin install snupi-research@SNUPI
claude plugin install snupi-paperhub@SNUPI
