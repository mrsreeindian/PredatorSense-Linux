KVER ?= $(shell uname -r)
PREFIX ?= /usr
VERSION := 1.2.0
APP_ID := org.predatorsense.PredatorSense

.PHONY: all module test check install install-host dry-run uninstall flatpak-build flatpak-install dist clean

all: module

module:
	$(MAKE) -C kernel KVER=$(KVER)

test:
	python3 -m unittest discover -s tests -v

check:
	./install.sh --check

dry-run:
	./install.sh --dry-run

install:
	./install.sh --kver "$(KVER)" --prefix "$(PREFIX)"

install-host:
	./install.sh --host-only --kver "$(KVER)" --prefix "$(PREFIX)"

uninstall:
	./uninstall.sh --prefix "$(PREFIX)"

flatpak-build:
	./flatpak/build-flatpak.sh

flatpak-install:
	./flatpak/install-flatpak.sh

dist:
	mkdir -p dist
	git archive --format=tar.gz --prefix=predatorsense-linux-$(VERSION)/ -o dist/predatorsense-linux-$(VERSION).tar.gz HEAD

clean:
	$(MAKE) -C kernel KVER=$(KVER) clean
	rm -rf dist build predatorsense_linux.egg-info
