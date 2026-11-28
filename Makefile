PYTHON ?= python3
BUILD_JOBS ?= 8
export PYTHON BUILD_JOBS

.PHONY: check fetch preflight build verify

check:
	shellcheck scripts/*.sh
	$(PYTHON) -m ruff format --check scripts
	$(PYTHON) -m ruff check scripts
	$(PYTHON) -m mypy --strict scripts
	printf '%s  %s\n' "$$(jq -er .lineage.manifest_sha256 locks/inputs.json)" locks/lineage-24.0.xml | sha256sum --check

fetch preflight build verify: | out

out:
	mkdir -p out

fetch:
	flock out/build.lock bash scripts/inputs.sh

preflight:
	flock out/build.lock bash scripts/build.sh preflight

build:
	flock out/build.lock bash scripts/build.sh build

verify:
	flock out/build.lock bash scripts/verify.sh
