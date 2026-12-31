# Maintainer: TahsinCr <Tahsincr@outlook.com>
pkgname=siopechat
pkgver=2.6.7
pkgrel=1
pkgdesc="Split-pane terminal workspace for ChatGPT, Gemini, Claude, and Grok"
arch=('x86_64' 'aarch64')
url="https://github.com/TahsinCr/siopechat"
license=('GPL-3.0-only')
depends=('python>=3.10')
optdepends=('portaudio: microphone support for voice dictation')
makedepends=('python-pip')
options=('!strip' '!debug')
noextract=("siopechat-${pkgver}.tar.gz")
source=("https://files.pythonhosted.org/packages/source/s/siopechat/siopechat-${pkgver}.tar.gz")
sha256sums=('2705bdceefdf84f426adad63b66f4e8c835e736340183b6c755999010e10df52')

package() {
  local venv_dir="/opt/${pkgname}/venv"
  local sdist="${srcdir}/siopechat-${pkgver}.tar.gz"

  python -m venv "${pkgdir}${venv_dir}"
  "${pkgdir}${venv_dir}/bin/python" -m pip install \
    --no-cache-dir --disable-pip-version-check --prefer-binary "${sdist}"

  # Strip staging pkgdir prefix from generated venv metadata and wrapper scripts.
  sed -i "s|${pkgdir}||g" "${pkgdir}${venv_dir}/pyvenv.cfg"
  local f
  for f in "${pkgdir}${venv_dir}/bin/"*; do
    [ -f "$f" ] || continue
    if grep -Iq . "$f" 2>/dev/null; then
      sed -i "s|${pkgdir}||g" "$f"
    fi
  done

  install -d "${pkgdir}/usr/bin"
  cat > "${pkgdir}/usr/bin/siopechat" <<'EOF'
#!/usr/bin/env sh
export SIOPECHAT_INSTALL_METHOD="${SIOPECHAT_INSTALL_METHOD:-aur}"
exec /opt/siopechat/venv/bin/siopechat "$@"
EOF
  chmod 755 "${pkgdir}/usr/bin/siopechat"

  install -d "${pkgdir}/usr/share/licenses/${pkgname}" "${pkgdir}/usr/share/doc/${pkgname}"
  tar -xOf "${sdist}" "siopechat-${pkgver}/LICENSE" > "${pkgdir}/usr/share/licenses/${pkgname}/LICENSE"
  tar -xOf "${sdist}" "siopechat-${pkgver}/COPYRIGHT" > "${pkgdir}/usr/share/licenses/${pkgname}/COPYRIGHT"
  tar -xOf "${sdist}" "siopechat-${pkgver}/README.md" > "${pkgdir}/usr/share/doc/${pkgname}/README.md"
  chmod 644 "${pkgdir}/usr/share/licenses/${pkgname}/"* "${pkgdir}/usr/share/doc/${pkgname}/README.md"
}
