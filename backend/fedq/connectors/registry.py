from __future__ import annotations

from fedq.catalog.store import SourceInfo
from fedq.connectors.base import Connector, ConnectorError
from fedq.connectors.csvfile import CsvConnector
from fedq.connectors.mongodb import MongoConnector
from fedq.connectors.postgres import PostgresConnector
from fedq.connectors.xmlfile import XmlConnector

KINDS: dict[str, type[Connector]] = {
    "postgres": PostgresConnector,
    "mongodb": MongoConnector,
    "csv": CsvConnector,
    "xml": XmlConnector,
}

CONFIG_FIELDS = {
    "postgres": [
        {"key": "dsn", "label": "Connection string", "placeholder": "host=localhost dbname=crm user=reader"},
        {"key": "schema", "label": "Schema", "placeholder": "public"},
        {"key": "password_env", "label": "Password environment variable (optional)", "placeholder": "PG_PASSWORD"},
    ],
    "mongodb": [
        {"key": "uri", "label": "Connection URI", "placeholder": "mongodb://localhost:27017"},
        {"key": "database", "label": "Database", "placeholder": "orders"},
        {"key": "sample_size", "label": "Documents to sample for schema", "placeholder": "1000"},
    ],
    "csv": [
        {"key": "path", "label": "Folder containing .csv files", "placeholder": "~/data/catalog"},
    ],
    "xml": [
        {"key": "path", "label": "Folder containing .xml files (one table per file, one row per child of the root)",
         "placeholder": "~/data/supplier_feeds"},
    ],
}


def make_connector(source: SourceInfo) -> Connector:
    cls = KINDS.get(source.kind)
    if cls is None:
        raise ConnectorError(f"unknown source type '{source.kind}'")
    return cls(source)
