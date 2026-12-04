# Maintainer: John Varghese (J0X) <https://github.com/John-Varghese-EH>
pkgname=linux-iprojection
pkgver=1.4.1
_srcver=1.4.1
pkgrel=1
pkgdesc="Native Linux control & casting app for Epson projectors"
arch=('any')
url="https://github.com/John-Varghese-EH/Linux-iProjection"
license=('AGPL-3.0-or-later')
depends=(
  'python'
  'python-gobject'
  'python-zeroconf'
  'python-pillow'
  'python-pystray'
  'gtk4'
  'libadwaita'
  'gst-plugins-good'
  'gst-plugins-bad'
  'gst-plugins-ugly'
  'gst-plugin-pipewire'
)
optdepends=(
  'gst-vaapi: Intel/AMD VA-API hardware video encoding'
)
makedepends=('python-build' 'python-installer' 'python-wheel' 'python-setuptools' 'glib2')
source=("$pkgname-$pkgver.tar.gz::$url/releases/download/v$pkgver/$pkgname-$_srcver.tar.gz")
sha256sums=('8059cd82137d451b0679218e1f28bb2307f0cbbfb4642af0ac1d0240c29e14f5')

build() {
  cd "$srcdir"
  if [ -d "$pkgname-$_srcver" ]; then
    cd "$pkgname-$_srcver"
  elif [ -d "linux_iprojection-$_srcver" ]; then
    cd "linux_iprojection-$_srcver"
  elif [ -d "Linux-iProjection-$_srcver" ]; then
    cd "Linux-iProjection-$_srcver"
  fi
  glib-compile-resources --sourcedir=data data/linux_iprojection.gresource.xml --target=data/linux_iprojection.gresource
  python -m build --wheel --no-isolation
}

package() {
  cd "$srcdir"
  if [ -d "$pkgname-$_srcver" ]; then
    cd "$pkgname-$_srcver"
  elif [ -d "linux_iprojection-$_srcver" ]; then
    cd "linux_iprojection-$_srcver"
  elif [ -d "Linux-iProjection-$_srcver" ]; then
    cd "Linux-iProjection-$_srcver"
  fi
  python -m installer --destdir="$pkgdir" dist/*.whl

  # Install desktop file, icon, metainfo, gresource, and license
  install -Dm644 data/dev.linux_iprojection.LinuxIProjection.desktop "$pkgdir/usr/share/applications/dev.linux_iprojection.LinuxIProjection.desktop"
  install -Dm644 data/icons/hicolor/scalable/apps/dev.linux_iprojection.LinuxIProjection.svg "$pkgdir/usr/share/icons/hicolor/scalable/apps/dev.linux_iprojection.LinuxIProjection.svg"
  install -Dm644 data/dev.linux_iprojection.LinuxIProjection.metainfo.xml "$pkgdir/usr/share/metainfo/dev.linux_iprojection.LinuxIProjection.metainfo.xml"
  install -Dm644 data/linux_iprojection.gresource "$pkgdir/usr/share/linux-iprojection/linux_iprojection.gresource"
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
}
