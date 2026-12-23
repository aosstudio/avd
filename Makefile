PYTHON ?= python3
BUILD_JOBS ?= 8
AVD_ABI ?= x86_64
BUILD_COMMON_PYTHON := $(abspath build-common/python)
export PYTHON BUILD_JOBS AVD_ABI
export PYTHONPATH := $(BUILD_COMMON_PYTHON)$(if $(PYTHONPATH),:$(PYTHONPATH))
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: check fetch preflight build verify catalog catalog-releases

check: check-scripts
	shellcheck ci/*.sh
	printf '%s  %s\n' "$$(jq -er .lineage.manifest_sha256 locks/inputs.json)" locks/lineage-24.0.xml | sha256sum --check

check-scripts: export MYPYPATH := $(BUILD_COMMON_PYTHON)$(if $(MYPYPATH),:$(MYPYPATH))
include build-common/mk/check.mk

fetch preflight build verify: | out

out:
	mkdir -p out

fetch:
	flock out/build.lock $(PYTHON) scripts/product_apps.py fetch
	flock out/build.lock bash scripts/inputs.sh

preflight:
	flock out/build.lock bash scripts/build.sh preflight

build:
	flock out/build.lock bash scripts/build.sh build

verify:
	flock out/build.lock bash scripts/verify.sh

catalog-releases: | out
	gh api --paginate --jq '.[] | @json' 'repos/aosstudio/avd/releases?per_page=100' > out/catalog-releases.jsonl

catalog: catalog-releases
	$(PYTHON) scripts/system_image.py --releases out/catalog-releases.jsonl --out "$(or $(FEED),out/catalog-$(AVD_ABI))"
