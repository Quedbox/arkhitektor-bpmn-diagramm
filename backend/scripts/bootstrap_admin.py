"""Create the first admin interactively; never put credentials in command arguments."""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
from app.jobs import JobStore
from app.product_store import ProductError, ProductStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    password = getpass.getpass("Пароль первого администратора: ")
    if password != getpass.getpass("Повторите пароль: "):
        parser.error("Пароли не совпадают")
    jobs = JobStore()
    try:
        user = ProductStore(jobs).create_user(
            args.username, password, "admin", bootstrap=True
        )
        print("Администратор создан: " + user["username"])
    except ProductError as error:
        parser.error(str(error))
    finally:
        jobs.close()


if __name__ == "__main__":
    main()
