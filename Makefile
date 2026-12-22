# Out-of-tree Buildroot build. Override WORK (or put it in an untracked local.mk)
# to keep the ~10 GB of build dirs elsewhere.
-include local.mk
BUILDROOT_VERSION ?= 2025.02.9
WORK        ?= $(CURDIR)/.cache
BR          ?= $(WORK)/buildroot
O           ?= $(WORK)/output
export BR2_DL_DIR ?= $(WORK)/dl
CCACHE_DIR  ?= $(WORK)/ccache
export BR2_CCACHE_DIR = $(CCACHE_DIR)
export CCACHE_COMPILERCHECK ?= content
EXT         := $(CURDIR)/br2-external
BRMAKE      = $(MAKE) -C $(BR) O=$(O) BR2_EXTERNAL=$(EXT)
JOBS        ?= 12

.PHONY: all buildroot config build menuconfig savedefconfig clean sizes

all: build

$(BR)/Makefile:
	git clone --depth 1 -b $(BUILDROOT_VERSION) https://gitlab.com/buildroot.org/buildroot.git $(BR)

config: $(BR)/Makefile
	$(BRMAKE) rpi2_lg_exporter_defconfig

build: config
	$(BRMAKE) -j$(JOBS)

menuconfig:
	$(BRMAKE) menuconfig

savedefconfig:
	$(BRMAKE) savedefconfig BR2_DEFCONFIG=$(EXT)/configs/rpi2_lg_exporter_defconfig

sizes:
	@ls -l $(O)/images/ | grep -E 'img|ext4|vfat|raucb|zImage|u-boot'
	@du -sh $(O)/target

clean:
	rm -rf $(O)
