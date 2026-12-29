"""Create the MySQL database and user named in DATABASE_URL, then test the login."""
import re
from getpass import getpass

import pymysql
from sqlalchemy.engine import make_url

from backend.settings import database_url


def main():
    url = make_url(database_url())
    if not url.drivername.startswith("mysql"):
        raise SystemExit("DATABASE_URL is not a MySQL URL. Check the .env file.")
    if not url.password or not re.fullmatch(r"\w+", url.database or ""):
        raise SystemExit("DATABASE_URL needs a password and a simple database name.")

    host, port = url.host or "127.0.0.1", url.port or 3306
    print(f"Using user={url.username} host={host} port={port} database={url.database} "
          f"password length={len(url.password)}")

    root_password = getpass("MySQL root password (typing is hidden): ")
    admin = pymysql.connect(host=host, port=port, user="root", password=root_password)
    with admin, admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{url.database}` CHARACTER SET utf8mb4")
        for client in ("localhost", "127.0.0.1"):
            account = (url.username, client)
            cur.execute("CREATE USER IF NOT EXISTS %s@%s IDENTIFIED BY %s", (*account, url.password))
            cur.execute("ALTER USER %s@%s IDENTIFIED BY %s", (*account, url.password))
            cur.execute(f"GRANT ALL PRIVILEGES ON `{url.database}`.* TO %s@%s", account)
        admin.commit()

    pymysql.connect(host=host, port=port, user=url.username,
                    password=url.password, database=url.database).close()
    print("Success: the application user can log in.")


if __name__ == "__main__":
    main()