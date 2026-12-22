from __future__ import annotations

from typing import Any

import botocore

from lib.amazon import dynamodb_client
from lib.aws_sign_in import SIGNED_OUT_ERRORS


class LibraryBuildHistory:
    def __init__(self, logger):
        self.logger = logger

    def get_lib_key(self, buildparameters_obj: dict[str, Any], commit_hash: str):
        library = buildparameters_obj["library"]
        library_version = buildparameters_obj["library_version"]
        return f"{library}#{library_version}#{commit_hash}"

    def get_compiler_key(self, buildparameters_obj: dict[str, Any]):
        compiler = buildparameters_obj["compiler"]
        compiler_version = buildparameters_obj["compiler_version"]
        arch = buildparameters_obj["arch"]
        libcxx = buildparameters_obj["libcxx"]

        return f"{compiler}#{compiler_version}#{arch}#{libcxx}"

    def failed(self, buildparameters_obj: dict[str, Any], commit_hash: str):
        lib_key = self.get_lib_key(buildparameters_obj, commit_hash)
        compiler_key = self.get_compiler_key(buildparameters_obj)
        self.insert(lib_key, compiler_key, False)

    def success(self, buildparameters_obj: dict[str, Any], commit_hash: str):
        lib_key = self.get_lib_key(buildparameters_obj, commit_hash)
        compiler_key = self.get_compiler_key(buildparameters_obj)
        self.insert(lib_key, compiler_key, True)

    def insert(self, lib_key: str, compiler_key: str, success: bool):
        try:
            dynamodb_client.put_item(
                TableName="library-build-history",
                Item={"library": {"S": lib_key}, "compiler": {"S": compiler_key}, "success": {"BOOL": success}},
            )
        except SIGNED_OUT_ERRORS as e:
            self.logger.error(f"Failed to insert into library-build-history - No AWS credentials: {e}")
            return
        except botocore.exceptions.ClientError as e:
            self.logger.error(f"Failed to insert into library-build-history: {e}")
            return
