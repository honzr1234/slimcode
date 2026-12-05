# Maintainer: honzr1234 <tawerard@gmail.com>
pkgname=slimcode-git
_name=slimcode
pkgver=0.2.0
pkgrel=1
pkgdesc="Token-frugal AI coding agent: desktop app (GTK4) and terminal UI"
arch=('any')
url="https://github.com/honzr1234/slimcode"
license=('MIT')
depends=('python' 'python-gobject' 'gtk4' 'python-httpx')
optdepends=('gtksourceview5: syntax highlighting and line numbers in the code viewer'
            'python-textual: terminal UI (slimcode --tui)'
            'python-rich: terminal UI (slimcode --tui)'
            'git: new projects are git-initialised, file listing respects .gitignore'
            'ollama: run local models')
makedepends=('git' 'python-build' 'python-installer' 'python-setuptools' 'python-wheel')
provides=('slimcode')
conflicts=('slimcode')
source=("${_name}-src::git+${url}.git")
sha256sums=('SKIP')

pkgver() {
  cd "$srcdir/${_name}-src"
  printf "0.2.0.r%s.%s" "$(git rev-list --count HEAD)" "$(git rev-parse --short HEAD)"
}

build() {
  cd "$srcdir/${_name}-src"
  python -m build --wheel --no-isolation
}

package() {
  cd "$srcdir/${_name}-src"
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 data/dev.slimcode.App.desktop -t "$pkgdir/usr/share/applications/"
  install -Dm644 data/dev.slimcode.App.svg -t "$pkgdir/usr/share/icons/hicolor/scalable/apps/"
  install -Dm644 LICENSE -t "$pkgdir/usr/share/licenses/$pkgname/"
}
