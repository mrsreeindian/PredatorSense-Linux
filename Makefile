KVER ?= $(shell uname -r)
PREFIX ?= /usr/local

.PHONY: all module test install uninstall clean

all: module

module:
	$(MAKE) -C kernel KVER=$(KVER)

test:
	python3 -m unittest discover -s tests -v

install: module
	install -d /lib/modules/$(KVER)/updates/
	install -m 644 kernel/predator_sense.ko /lib/modules/$(KVER)/updates/predator_sense.ko
	depmod -a $(KVER)
	install -d /etc/udev/rules.d
	install -m 644 udev/99-predator-sense.rules /etc/udev/rules.d/99-predator-sense.rules
	install -d /etc/modules-load.d
	echo "predator_sense" > /etc/modules-load.d/predator-sense.conf
	python3 -m pip install --no-build-isolation --no-deps --break-system-packages . || true
	udevadm control --reload-rules
	modprobe predator_sense
	udevadm trigger --subsystem-match=wmi --subsystem-match=hwmon --subsystem-match=leds

uninstall:
	-rmmod predator_sense
	rm -f /lib/modules/$(KVER)/updates/predator_sense.ko
	rm -f /etc/udev/rules.d/99-predator-sense.rules
	rm -f /etc/modules-load.d/predator-sense.conf
	depmod -a $(KVER)

clean:
	$(MAKE) -C kernel KVER=$(KVER) clean
