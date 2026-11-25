obj-m += predator_sense.o

KVER ?= $(shell uname -r)
KDIR ?= /lib/modules/$(KVER)/build
HERE := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
LLVM_FLAG := $(if $(shell grep -q '^CONFIG_CC_IS_CLANG=y' "$(KDIR)/.config" 2>/dev/null && echo 1),LLVM=1,)

all:
	@if printf '%s' "$(HERE)" | grep -q '[[:space:]]'; then \
		TMP_DIR=$$(mktemp -d /tmp/predator_sense_kbuild.XXXXXX); \
		trap 'rm -rf "$$TMP_DIR"' EXIT; \
		cp "$(HERE)/predator_sense.c" "$$TMP_DIR/predator_sense.c"; \
		printf 'obj-m += predator_sense.o\n' > "$$TMP_DIR/Makefile"; \
		$(MAKE) -C "$(KDIR)" M="$$TMP_DIR" $(LLVM_FLAG) modules && \
		cp "$$TMP_DIR/predator_sense.ko" "$(HERE)/predator_sense.ko"; \
	else \
		$(MAKE) -C "$(KDIR)" M="$(HERE)" $(LLVM_FLAG) modules; \
	fi

clean:
	@rm -f "$(HERE)/predator_sense.ko" "$(HERE)/predator_sense.o" "$(HERE)/predator_sense.mod"* "$(HERE)/modules.order" "$(HERE)/Module.symvers"
	@if ! printf '%s' "$(HERE)" | grep -q '[[:space:]]'; then \
		$(MAKE) -C "$(KDIR)" M="$(HERE)" $(LLVM_FLAG) clean; \
	fi
