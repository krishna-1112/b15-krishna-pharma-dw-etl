###############################################################################
# Script Name   : db_connector.py
# Objective     : MySQL connection factory and connection pool.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 21-12-2026
# Modified By   : Krishna
# Comments      : Connection details come from the [mysql] section of config.ini.
#                 Every connection has autocommit switched off.
###############################################################################

"""
Pseudocode:
Step 1: Open a plain connection without a database (used to run the DDL).
Step 2: Create a connection pool on the project database.
Step 3: Roll back and close connections safely.
"""

import logging

import mysql.connector
from mysql.connector import pooling

from common import LOGGER_NAME

log = logging.getLogger(LOGGER_NAME)


def connection_settings(db):
    """Turn the [mysql] config section into connector settings."""
    return {"host": db["host"], "port": int(db["port"]), "user": db["user"],
            "password": db["password"], "autocommit": False}


def connect_server(db):
    """Open one connection without a database, because the DDL creates the database."""
    return mysql.connector.connect(**connection_settings(db))


def create_pool(db):
    """Create a connection pool on the project database."""
    return pooling.MySQLConnectionPool(pool_name="pharma_pool",
                                       pool_size=int(db["pool_size"]),
                                       database=db["database"], **connection_settings(db))


def rollback(conn):
    """Undo the open transaction, if there is a connection."""
    if conn is not None and conn.is_connected():
        conn.rollback()
        log.warning("    ROLLBACK: changes since the last commit were undone")


def close(conn, cursor):
    """Close the cursor and the connection (a pooled connection goes back to the pool)."""
    if cursor is not None:
        cursor.close()
    if conn is not None and conn.is_connected():
        conn.close()
        log.info("    MySQL connection closed")
