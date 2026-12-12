"""Start the iOS web application on loopback for the public HTTPS gateway."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops"))
from ios_gateway import main


if __name__ == "__main__":
    main(["--origin", "https://paper.example.com",
          "--legacy-origin", "https://198.51.100.10:18444",
          "--alternate-origin", "https://mobile.paper.example.com",
          "--static-dir", str(ROOT / "ios_web"), *sys.argv[1:]])
