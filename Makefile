# linux-iprojection - Built by John Varghese (J0X) | https://github.com/John-Varghese-EH

PYTHON ?= python3
VERSION := $(shell $(PYTHON) -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
APP_ID := dev.linux_iprojection.LinuxIProjection

.PHONY: run test lint appimage flatpak flatpak-bundle flatpak-verify test-gstreamer deb aur dist-tar clean run-cli check-deps doctor

run:
	@echo "Starting linux-iprojection $(VERSION) …"
	glib-compile-resources --sourcedir=data data/linux_iprojection.gresource.xml --target=data/linux_iprojection.gresource
	$(PYTHON) -m venv .venv --system-site-packages 2>/dev/null || true
	.venv/bin/pip install -q -e . 2>/dev/null || true
	PYTHONPATH=src .venv/bin/linux-iprojection

test:
	$(PYTHON) -m venv .venv --system-site-packages 2>/dev/null || true
	.venv/bin/pip install -q -e ".[dev]" 2>/dev/null || true
	.venv/bin/python -m pytest tests/ -v

lint:
	$(PYTHON) -m venv .venv --system-site-packages 2>/dev/null || true
	.venv/bin/pip install -q ruff 2>/dev/null || true
	.venv/bin/ruff check src/ tests/

appimage:
	@echo "Building AppImage for linux-iprojection $(VERSION) …"
	bash packaging/build-appimage.sh

flatpak:
	@echo "Building Flatpak for linux-iprojection $(VERSION) …"
	flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo 2>/dev/null || true
	flatpak-builder --user --install-deps-from=flathub --force-clean --repo=repo build-dir packaging/flatpak/$(APP_ID).yml

flatpak-bundle: flatpak
	@echo "Packaging distributable .flatpak bundle …"
	mkdir -p dist
	flatpak build-bundle repo dist/linux-iprojection-x86_64.flatpak $(APP_ID)
	@echo "Bundle: dist/linux-iprojection-x86_64.flatpak"
	sha256sum dist/linux-iprojection-x86_64.flatpak

flatpak-verify:
	@echo "Verifying x264enc + synthetic encode inside the built sandbox …"
	flatpak-builder --run build-dir packaging/flatpak/$(APP_ID).yml gst-inspect-1.0 x264enc
	flatpak-builder --run build-dir packaging/flatpak/$(APP_ID).yml bash /app/share/linux-iprojection/tests/encode_test.sh

test-gstreamer:
	@echo "Running synthetic H.264 encode test on the host …"
	bash tests/gstreamer/encode_test.sh

doctor:
	@$(PYTHON) -c "import sys; sys.path.insert(0, 'src'); from linux_iprojection.doctor import print_doctor_report, run_diagnostics; print_doctor_report(run_diagnostics())"

deb:
	@echo "Building Debian package for linux-iprojection $(VERSION) …"
	glib-compile-resources --sourcedir=data data/linux_iprojection.gresource.xml --target=data/linux_iprojection.gresource
	mkdir -p build-deb
	cp -r src data tests docs packaging Makefile pyproject.toml README.md LICENSE THIRD_PARTY_NOTICES.md run.sh build-deb/
	cp -r packaging/debian build-deb/
	cd build-deb && dpkg-buildpackage -us -uc -b
	mkdir -p dist
	mv *.deb dist/
	rm -rf build-deb

deb-src:
	@echo "Building Launchpad PPA source package for linux-iprojection $(VERSION) …"
	bash packaging/debian/build-source-package.sh

snap:
	@echo "Building Snap package for linux-iprojection $(VERSION) …"
	snapcraft

aur: dist-tar
	@echo "Preparing AUR package for linux-iprojection $(VERSION) …"
	glib-compile-resources --sourcedir=data data/linux_iprojection.gresource.xml --target=data/linux_iprojection.gresource
	makepkg --printsrcinfo > .SRCINFO
	mkdir -p build-aur
	cp PKGBUILD .SRCINFO build-aur/
	cp dist/linux-iprojection-$(VERSION).tar.gz build-aur/
	cd build-aur && makepkg -sf --noconfirm
	mkdir -p dist
	mv build-aur/*.pkg.tar.zst dist/ || true
	rm -rf build-aur

dist-tar:
	@echo "Building tarball linux-iprojection-$(VERSION).tar.gz …"
	mkdir -p dist
	tar czf dist/linux-iprojection-$(VERSION).tar.gz \
		--transform='s,^,linux-iprojection-$(VERSION)/,' \
		--exclude='.git' --exclude='__pycache__' --exclude='.venv' \
		--exclude='dist' --exclude='build-dir' --exclude='reference' \
		--exclude='*.egg-info' --exclude='.pytest_cache' --exclude='.ruff_cache' \
		--exclude='scratch.py' \
		src/ data/ tests/ docs/ packaging/ PKGBUILD \
		pyproject.toml Makefile LICENSE README.md \
		THIRD_PARTY_NOTICES.md run.sh
	@echo "Created dist/linux-iprojection-$(VERSION).tar.gz"

clean:
	rm -rf .venv dist build-dir build-deb build-aur .flatpak-builder *.egg-info .pytest_cache .ruff_cache
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

run-cli:
	@echo "Running linux-iprojection CLI (discover) …"
	$(PYTHON) -m venv .venv --system-site-packages 2>/dev/null || true
	.venv/bin/pip install -q -e . 2>/dev/null || true
	PYTHONPATH=src .venv/bin/linux-iprojection discover

check-deps:
	@echo "Checking runtime dependencies …"
	@echo -n "  Python 3.10+:    " && $(PYTHON) --version
	@echo -n "  GStreamer:       " && gst-inspect-1.0 --version | head -1
	@echo -n "  pipewiresrc:     " && (gst-inspect-1.0 pipewiresrc >/dev/null 2>&1 && echo "OK" || echo "MISSING")
	@echo -n "  x264enc:         " && (gst-inspect-1.0 x264enc >/dev/null 2>&1 && echo "OK" || echo "MISSING")
	@echo -n "  vaapih264enc:    " && (gst-inspect-1.0 vaapih264enc >/dev/null 2>&1 && echo "OK (VAAPI HW)" || echo "not available (SW fallback)")
	@echo -n "  webrtcbin:       " && (gst-inspect-1.0 webrtcbin >/dev/null 2>&1 && echo "OK" || echo "MISSING (install gst-plugins-bad)")
	@echo -n "  opusenc:         " && (gst-inspect-1.0 opusenc >/dev/null 2>&1 && echo "OK" || echo "MISSING")
	@echo -n "  PipeWire:        " && (pw-cli --version 2>/dev/null | head -1 || echo "MISSING")
	@echo "Done."

