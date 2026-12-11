"""Publish and inspect immutable parameter datasets in a private local store."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

from pydantic import Field

from .models import ID, Contract, DatasetDefinition, DatasetLimits, DatasetMetadata, Positive
from .parser import DatasetError, parse_dataset
from .preview import preview_dataset
from .relations import KeyJoin, RowAlignment, compose_with_content


class Source(Contract):
    path: Path
    definition: DatasetDefinition


class RelatedSource(Source):
    relation: RowAlignment | KeyJoin


class Manifest(Contract):
    base: Source
    inputs: Annotated[tuple[RelatedSource, ...], Field(min_length=1, max_length=127)]
    dataset_id: ID
    version: Positive


def bounded_read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise DatasetError("DATASET_LIMIT_EXCEEDED")
    return data


def publish(store, path):
    manifest = Manifest.model_validate_json(bounded_read(path, 1024 * 1024))
    remaining = DatasetLimits().max_bytes

    def load(source):
        nonlocal remaining
        data = bounded_read(path.parent / source.path, remaining)
        remaining -= len(data)
        return parse_dataset(data, source.definition)

    base = load(manifest.base)
    inputs = tuple((load(source), source.relation) for source in manifest.inputs)
    dataset, raw = compose_with_content(
        base, inputs, dataset_id=manifest.dataset_id, version=manifest.version
    )
    meta = dataset.metadata
    ref = meta.ref
    key = (ref.project_id, ref.dataset_id, ref.version)
    os.close(os.open(store, os.O_CREAT | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(store)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS dataset_versions (
            project TEXT, dataset TEXT, version INTEGER, metadata TEXT NOT NULL,
            content BLOB NOT NULL, PRIMARY KEY(project, dataset, version))""")
        db.execute(
            "INSERT INTO dataset_versions VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(project, dataset, version) DO NOTHING",
            (*key, meta.model_dump_json(), raw),
        )
        existing = stored_dataset(db, *key)
        if existing.metadata != meta:
            raise DatasetError("DATASET_VERSION_CONFLICT")
    return meta


def stored_dataset(db, project, dataset, version):
    row = db.execute(
        "SELECT metadata, content FROM dataset_versions "
        "WHERE project=? AND dataset=? AND version=?",
        (project, dataset, version),
    ).fetchone()
    if row is None:
        raise DatasetError("DATASET_VERSION_UNKNOWN")
    meta = DatasetMetadata.model_validate_json(row[0])
    parsed = parse_dataset(
        row[1],
        DatasetDefinition(
            project_id=project,
            dataset_id=dataset,
            version=version,
            format=meta.format,
            columns=meta.columns,
        ),
    )
    if parsed.metadata != meta:
        raise DatasetError("DATASET_VERSION_CORRUPT")
    return parsed


def read_version(store, project, dataset, version):
    with closing(sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return stored_dataset(db, project, dataset, version)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("publish").add_argument("manifest", type=Path)
    read = commands.add_parser("read")
    read.add_argument("project")
    read.add_argument("dataset")
    read.add_argument("version", type=int)
    args = parser.parse_args()
    try:
        if args.command == "publish":
            result = publish(args.store, args.manifest).model_dump()
        else:
            dataset = read_version(args.store, args.project, args.dataset, args.version)
            result = {
                "metadata": dataset.metadata.model_dump(),
                "preview": preview_dataset(dataset),
            }
    except DatasetError as exc:
        parser.exit(1, exc.code + "\n")
    except (OSError, ValueError, sqlite3.Error, OverflowError):
        parser.exit(1, "DATASET_VERSION_INVALID\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
