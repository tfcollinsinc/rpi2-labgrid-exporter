PYTHON_USBSDMUX_VERSION = 25.8
PYTHON_USBSDMUX_SOURCE = usbsdmux-$(PYTHON_USBSDMUX_VERSION).tar.gz
PYTHON_USBSDMUX_SITE = https://files.pythonhosted.org/packages/fd/dd/44bdcab2b532dbb6e1d014a08b35152c9b173cfcb355aba84b3989067c64
PYTHON_USBSDMUX_SETUP_TYPE = setuptools
PYTHON_USBSDMUX_DEPENDENCIES = host-python-setuptools-scm
PYTHON_USBSDMUX_LICENSE = LGPL-2.1+

define PYTHON_USBSDMUX_INSTALL_UDEV
	$(INSTALL) -D -m 0644 $(@D)/contrib/udev/99-usbsdmux.rules \
		$(TARGET_DIR)/usr/lib/udev/rules.d/99-usbsdmux.rules
endef
PYTHON_USBSDMUX_POST_INSTALL_TARGET_HOOKS += PYTHON_USBSDMUX_INSTALL_UDEV
$(eval $(python-package))
