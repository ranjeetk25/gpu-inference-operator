SHELL := /bin/sh
.DEFAULT_GOAL := test
TOOLS := $(CURDIR)/bin
export PATH := $(TOOLS):$(PATH)
CHART := charts/gpu-inference-operator
.PHONY: generate manifests test envtest lint-fix tools chart router build verify

tools:
	mkdir -p bin
	GOBIN=$(TOOLS) go install sigs.k8s.io/controller-tools/cmd/controller-gen@v0.23.0
	GOBIN=$(TOOLS) go install sigs.k8s.io/controller-runtime/tools/setup-envtest@v0.25.3

generate:
	controller-gen object paths=./api/...
	$(MAKE) manifests

manifests:
	controller-gen crd rbac:roleName=manager-role paths=./... output:crd:artifacts:config=config/crd/bases output:rbac:artifacts:config=config/rbac
	mkdir -p $(CHART)/crds $(CHART)/files
	cp config/crd/bases/*.yaml $(CHART)/crds/
	cp config/rbac/role.yaml $(CHART)/files/

lint-fix:
	gofmt -w api cmd internal

test:
	go vet ./...
	go test -count=1 -race ./...

build:
	go build -trimpath -o bin/manager ./cmd

chart:
	mkdir -p bin
	helm lint --strict $(CHART)
	helm template pools $(CHART) --namespace lab --include-crds > bin/chart.yaml

router:
	./scripts/render-router.sh

envtest: chart router
	python3 scripts/fetch_crds.py
	@set -eu; assets="$${KUBEBUILDER_ASSETS:-}"; \
	if test -z "$$assets"; then assets=$$(setup-envtest use -p path 1.37.0); fi; \
	KUBEBUILDER_ASSETS="$$assets" go test -count=1 -race -tags=envtest -timeout 150s -v ./internal/controller

verify: test build envtest
	python3 -B -m unittest discover -s scripts -p 'test_*.py'
