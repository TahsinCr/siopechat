class Siopechat < Formula
  desc "Textual split-pane terminal workspace for SiopeChat"
  homepage "https://github.com/TahsinCr/siopechat"
  url "https://files.pythonhosted.org/packages/source/s/siopechat/siopechat-2.1.1.tar.gz"
  sha256 "7c1ea9f46a88088f3741283066dddaecb6a96aec6e999d1e5dcf0b67620448b5"
  license "GPL-3.0-only"

  depends_on "python@3.12"

  def install
    system Formula["python@3.12"].opt_bin/"python3.12", "-m", "venv", libexec
    system libexec/"bin/python", "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check", buildpath
    (bin/"siopechat").write <<~EOS
      #!/bin/sh
      export SIOPECHAT_INSTALL_METHOD="${SIOPECHAT_INSTALL_METHOD:-homebrew}"
      exec "#{libexec}/bin/siopechat" "$@"
    EOS
    (bin/"siopechat").chmod 0755
  end

  test do
    assert_match "SiopeChat", shell_output("#{bin}/siopechat --help")
  end
end
