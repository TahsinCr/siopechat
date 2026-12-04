# Maintainer: TahsinCr <Tahsincr@outlook.com>
pkgname=siopechat
pkgver=2.0.0
pkgrel=1
pkgdesc="Textual split-pane terminal workspace for SiopeChat"
arch=('any')
url="https://github.com/TahsinCr/siopechat"
license=('GPL-3.0-only')
depends=('python>=3.10')
makedepends=('python-pip')
source=("https://files.pythonhosted.org/packages/source/s/siopechat/siopechat-${pkgver}.tar.gz")
sha256sums=('76c665c9af310ca1afa290187b607ac340753cb7e3f15a9e9e04123929acf5b6')

package() {
  local venv_dir="/opt/${pkgname}/venv"
  python -m venv "${pkgdir}${venv_dir}"
  "${pkgdir}${venv_dir}/bin/python" -m pip install --no-cache-dir --disable-pip-version-check \
    "${srcdir}/siopechat-${pkgver}.tar.gz"

  install -d "${pkgdir}/usr/bin"
  cat > "${pkgdir}/usr/bin/siopechat" <<'EOF'
#!/usr/bin/env sh
export SIOPECHAT_INSTALL_METHOD="${SIOPECHAT_INSTALL_METHOD:-aur}"
exec /opt/siopechat/venv/bin/siopechat "$@"
EOF
  chmod 755 "${pkgdir}/usr/bin/siopechat"
}
