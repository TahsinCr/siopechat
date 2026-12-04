class Siopechat < Formula
  desc "Textual split-pane terminal workspace for SiopeChat"
  homepage "https://github.com/TahsinCr/siopechat"
  url "https://files.pythonhosted.org/packages/source/s/siopechat/siopechat-2.0.0.tar.gz"
  sha256 "76c665c9af310ca1afa290187b607ac340753cb7e3f15a9e9e04123929acf5b6"
  license "GPL-3.0-only"

  depends_on "python@3.12"
  depends_on "uv" => :build

  def install
    system "uv", "venv", libexec, "--python", Formula["python@3.12"].opt_bin/"python3.12"
    system "uv", "pip", "install", "--python", libexec/"bin/python", buildpath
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
