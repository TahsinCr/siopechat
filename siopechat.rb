class Siopechat < Formula
  desc "Textual split-pane terminal workspace for SiopeChat"
  homepage "https://github.com/TahsinCr/siopechat"
  url "https://files.pythonhosted.org/packages/source/s/siopechat/siopechat-2.1.1.tar.gz"
  sha256 "7c1ea9f46a88088f3741283066dddaecb6a96aec6e999d1e5dcf0b67620448b5"
  license "GPL-3.0-only"

  livecheck do
    url "https://pypi.org/simple/siopechat/"
    regex(%r{href=.*?/siopechat[._-]v?(\d+(?:\.\d+)+)\.t}i)
  end

  PYTHON_CANDIDATES = %w[python3.15 python3.14 python3.13 python3.12 python3.11 python3.10 python3].freeze

  def self.find_python310_plus
    prefixes = [ENV["HOMEBREW_PREFIX"], "/opt/homebrew", "/usr/local", "/usr"].compact.uniq
    PYTHON_CANDIDATES.each do |name|
      candidates = prefixes.map { |p| File.join(p, "bin", name) }
      candidates << which(name).to_s if respond_to?(:which) && which(name)
      candidates.uniq.each do |exe|
        next unless File.executable?(exe)
        if Kernel.system(exe, "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)")
          return exe
        end
      end
    end
    nil
  end

  depends_on "python@3.10" if find_python310_plus.nil?

  def install
    py = self.class.find_python310_plus || Formula["python@3.10"].opt_bin/"python3.10"
    system py, "-m", "venv", libexec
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
