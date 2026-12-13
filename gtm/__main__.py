import os

from waitress import serve

from gtm.app import create_app


def main() -> None:
    serve(create_app(), host=os.getenv("GTM_HOST", "127.0.0.1"), port=5000, threads=4)


if __name__ == "__main__":
    main()
