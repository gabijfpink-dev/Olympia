"""Liga a plataforma:  python -m plataforma

Opções:
    --porta 8000        porta do site (padrão 8000)
    --rede              deixa outras pessoas da mesma rede (escritório) acessarem
    --dados PASTA       onde ficam banco, imagens e tokens (padrão: plataforma_dados)
    --sem-navegador     não abre o navegador sozinho
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import webbrowser


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m plataforma", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--porta", type=int, default=8000)
    parser.add_argument("--rede", action="store_true")
    parser.add_argument("--dados", default="plataforma_dados")
    parser.add_argument("--sem-navegador", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from dotenv import load_dotenv
    load_dotenv()  # META_GRAPH_VERSION / LINKEDIN_VERSION / SCHEDULER_TIMEZONE, se houver

    from waitress import serve

    from plataforma.app import create_app

    app = create_app(os.path.abspath(args.dados))
    host = "0.0.0.0" if args.rede else "127.0.0.1"
    url = f"http://localhost:{args.porta}"
    print("\n  Olympia Social está no ar:", url)
    if args.rede:
        try:
            ip = socket.gethostbyname(socket.gethostname())
            print(f"  Na rede do escritório: http://{ip}:{args.porta}")
        except OSError:
            pass
    print("  Deixe esta janela aberta — fechar desliga a plataforma e o publicador.\n")
    if not args.sem_navegador:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    serve(app, host=host, port=args.porta, threads=8)
    return 0


if __name__ == "__main__":
    sys.exit(main())
