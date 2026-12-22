"""Tests for compiler routing functionality."""

import json
import unittest
from unittest.mock import MagicMock, patch

import pytest
from lib.compiler_routing import (
    CompilerRoutingError,
    batch_delete_items,
    batch_write_items,
    calculate_routing_changes,
    compilers_by_id,
    construct_environment_url,
    fetch_compilers_from_instance,
    fetch_discovery_compilers,
    generate_queue_name,
    generate_routing_info,
    get_current_routing_table,
    get_environment_routing_strategy,
    get_routing_table_stats,
    lookup_compiler_queue,
    lookup_compiler_routing,
    update_compiler_routing_table,
)
from requests.exceptions import HTTPError


class TestCompilerRouting(unittest.TestCase):
    """Tests for compiler routing module."""

    def setUp(self):
        """Set up test fixtures."""
        self.sample_discovery_data = {
            "compilers": [
                {
                    "id": "gcc-trunk",
                    "name": "GCC trunk",
                    "exe": "/usr/bin/gcc",
                },
                {
                    "id": "clang-trunk",
                    "name": "Clang trunk",
                    "exe": "/usr/bin/clang",
                    "remote": {"target": "gpu-server", "path": "/opt/compiler-explorer"},
                },
                {
                    "id": "nvcc-12",
                    "name": "NVCC 12.0",
                    "exe": "/usr/local/cuda/bin/nvcc",
                    "remote": {"target": "gpu-cluster", "path": "/opt/nvidia"},
                },
            ]
        }

        self.sample_routing_table = {
            "gcc-trunk": {
                "queueName": "prod-compilation-queue",
                "environment": "prod",
                "lastUpdated": "2025-01-01T00:00:00",
                "routingType": "queue",
                "targetUrl": "",
            },
            "old-compiler": {
                "queueName": "prod-compilation-queue",
                "environment": "prod",
                "lastUpdated": "2024-12-01T00:00:00",
                "routingType": "queue",
                "targetUrl": "",
            },
        }

    @patch("lib.compiler_routing.requests")
    def test_fetch_discovery_compilers_success(self, mock_requests):
        """Test successful compiler API fetching."""
        # Mock requests response
        mock_response = MagicMock()
        mock_response.json.return_value = [
            {
                "id": "gcc-trunk",
                "exe": "/usr/bin/gcc",
            },
            {
                "id": "clang-trunk",
                "exe": "/usr/bin/clang",
            },
            {
                "id": "nvcc-12",
                "exe": "/usr/local/cuda/bin/nvcc",
            },
            {
                "id": "remote-compiler",
                "exe": "/dev/null",
                "remote": {
                    "target": "https://godbolt.org:443",
                    "path": "/winprod/api/compiler/remote-compiler/compile",
                },
            },
        ]
        mock_requests.get.return_value = mock_response

        result = fetch_discovery_compilers("prod")

        expected = {
            "gcc-trunk": {
                "id": "gcc-trunk",
                "exe": "/usr/bin/gcc",
            },
            "clang-trunk": {
                "id": "clang-trunk",
                "exe": "/usr/bin/clang",
            },
            "nvcc-12": {
                "id": "nvcc-12",
                "exe": "/usr/local/cuda/bin/nvcc",
            },
            "remote-compiler": {
                "id": "remote-compiler",
                "exe": "/dev/null",
                "remote": {
                    "target": "https://godbolt.org:443",
                    "path": "/winprod/api/compiler/remote-compiler/compile",
                },
            },
        }

        self.assertEqual(result, expected)
        mock_requests.get.assert_called_once_with(
            "https://godbolt.org/api/compilers?fields=id,exe,remote,alias",
            headers={"Accept": "application/json"},
            timeout=30,
        )

    @patch("lib.compiler_routing.requests")
    def test_fetch_discovery_compilers_skips_execution_only_environments(self, mock_requests):
        """Execution-only environments have no compilers of their own to route to."""
        for environment in ("aarch64prod", "aarch64staging", "profileprod", "profilestaging"):
            self.assertEqual(fetch_discovery_compilers(environment), {})
        mock_requests.get.assert_not_called()

    @patch("lib.compiler_routing.requests")
    def test_fetch_discovery_compilers_not_found(self, mock_requests):
        """Test API not found."""
        mock_requests.get.side_effect = HTTPError("404 Not Found")
        mock_requests.exceptions.RequestException = Exception
        mock_requests.exceptions.HTTPError = HTTPError

        with self.assertRaises(CompilerRoutingError) as context:
            fetch_discovery_compilers("staging")

        self.assertIn("Failed to fetch compiler API", str(context.exception))

    @patch("lib.compiler_routing.requests")
    def test_fetch_discovery_compilers_invalid_json(self, mock_requests):
        """Test invalid JSON in API response."""
        mock_response = MagicMock()
        mock_response.json.side_effect = json.JSONDecodeError("Invalid JSON", "", 0)
        mock_requests.get.return_value = mock_response
        mock_requests.exceptions.RequestException = Exception

        with self.assertRaises(CompilerRoutingError) as context:
            fetch_discovery_compilers("staging")

        self.assertIn("Failed to parse compiler API JSON", str(context.exception))

    @patch("lib.compiler_routing.requests")
    def test_fetch_discovery_compilers_staging_url(self, mock_requests):
        """Test correct URL construction for staging environment."""
        mock_response = MagicMock()
        mock_response.json.return_value = []
        mock_requests.get.return_value = mock_response

        fetch_discovery_compilers("staging")

        mock_requests.get.assert_called_once_with(
            "https://godbolt.org/staging/api/compilers?fields=id,exe,remote,alias",
            headers={"Accept": "application/json"},
            timeout=30,
        )

    @patch("lib.compiler_routing.requests")
    def test_fetch_discovery_compilers_includes_dev_null(self, mock_requests):
        """Test that compilers with /dev/null exe paths are included."""
        mock_response = MagicMock()
        mock_response.json.return_value = [
            {
                "id": "valid-compiler",
                "exe": "/usr/bin/gcc",
            },
            {
                "id": "remote-compiler-1",
                "exe": "/dev/null",
                "remote": {
                    "target": "https://godbolt.org",
                    "path": "/winprod/api/compiler/remote-compiler-1/compile",
                },
            },
            {
                "id": "remote-compiler-2",
                "exe": None,
                "remote": {
                    "target": "https://godbolt.org",
                    "path": "/gpu/api/compiler/remote-compiler-2/compile",
                },
            },
            {
                "id": "another-valid",
                "exe": "/opt/compiler",
            },
        ]
        mock_requests.get.return_value = mock_response

        result = fetch_discovery_compilers("prod")

        # Should include all compilers including those with /dev/null or null exe
        expected = {
            "valid-compiler": {
                "id": "valid-compiler",
                "exe": "/usr/bin/gcc",
            },
            "remote-compiler-1": {
                "id": "remote-compiler-1",
                "exe": "/dev/null",
                "remote": {
                    "target": "https://godbolt.org",
                    "path": "/winprod/api/compiler/remote-compiler-1/compile",
                },
            },
            "remote-compiler-2": {
                "id": "remote-compiler-2",
                "exe": None,
                "remote": {
                    "target": "https://godbolt.org",
                    "path": "/gpu/api/compiler/remote-compiler-2/compile",
                },
            },
            "another-valid": {
                "id": "another-valid",
                "exe": "/opt/compiler",
            },
        }

        self.assertEqual(result, expected)
        self.assertEqual(len(result), 4)  # All 4 compilers should be included

    def test_generate_queue_name(self):
        self.assertEqual(generate_queue_name("prod"), "prod-compilation-queue")
        self.assertEqual(generate_queue_name("winprod"), "winprod-compilation-queue")

    def test_generate_routing_info_remote_compiler_url_env(self):
        """Test routing info generation for compilers with remote config in URL environment."""
        # Test compiler with /dev/null exe and remote config in a URL environment
        compiler_data = {
            "id": "remote-compiler",
            "exe": "/dev/null",
            "remote": {
                "target": "https://godbolt.org:443",
                "path": "/aarch64prod/api/compiler/remote-compiler/compile",
            },
        }

        result = generate_routing_info(compiler_data, "prod")

        expected = {
            "queueName": "",
            "queueEnvironment": "",
            "routingType": "url",
            "targetUrl": "https://godbolt.org/aarch64prod/api/compiler/remote-compiler/compile",
        }

        self.assertEqual(result, expected)

    def test_generate_routing_info_remote_compiler_queue_env(self):
        """Test routing info generation for compilers with remote config pointing to queue environment."""
        # Test compiler with /dev/null exe and remote config pointing to prod (queue environment)
        compiler_data = {
            "id": "remote-compiler",
            "exe": "/dev/null",
            "remote": {
                "target": "https://godbolt.org:443",
                "path": "/winprod/api/compiler/remote-compiler/compile",
            },
        }

        # Queued to winprod's own queue, coloured by winprod's colour
        result = generate_routing_info(compiler_data, "prod")

        expected = {
            "queueName": "winprod-compilation-queue",
            "queueEnvironment": "winprod",
            "routingType": "queue",
            "targetUrl": "",
        }

        self.assertEqual(result, expected)

    def test_generate_routing_info_staging_sends_winprod_remotes_to_winstaging(self):
        compiler_data = {
            "id": "remote-compiler",
            "exe": "/dev/null",
            "remote": {
                "target": "https://godbolt.org:443",
                "path": "/winprod/api/compiler/remote-compiler/compile",
            },
        }

        result = generate_routing_info(compiler_data, "staging")

        expected = {
            "queueName": "winstaging-compilation-queue",
            "queueEnvironment": "winstaging",
            "routingType": "queue",
            "targetUrl": "",
        }

        self.assertEqual(result, expected)

    def test_generate_routing_info_null_exe_compiler(self):
        """Test routing info generation for compilers with null exe and remote config."""
        # Test compiler with null exe and remote config in a URL environment
        compiler_data = {
            "id": "null-exe-compiler",
            "exe": None,
            "remote": {
                "target": "https://godbolt.org",
                "path": "/gpu/api/compiler/null-exe-compiler/compile",
            },
        }

        result = generate_routing_info(compiler_data, "prod")

        expected = {
            "queueName": "gpu-compilation-queue",
            "queueEnvironment": "gpu",
            "routingType": "queue",
            "targetUrl": "",
        }

        self.assertEqual(result, expected)

    @patch("lib.compiler_routing.dynamodb_client")
    def test_get_current_routing_table_success(self, mock_dynamodb_client):
        """Test successful routing table retrieval."""
        # Mock paginator response
        mock_paginator = MagicMock()
        mock_page_iterator = [
            {
                "Items": [
                    {
                        "compilerId": {"S": "gcc-trunk"},
                        "queueName": {"S": "prod-compilation-queue"},
                        "environment": {"S": "prod"},
                        "lastUpdated": {"S": "2025-01-01T00:00:00"},
                        "routingType": {"S": "queue"},
                        "targetUrl": {"S": ""},
                    },
                    {
                        "compilerId": {"S": "nvcc-12"},
                        "queueName": {"S": "gpu-compilation-queue"},
                        "environment": {"S": "prod"},
                        "lastUpdated": {"S": "2025-01-01T00:00:00"},
                        "routingType": {"S": "queue"},
                        "targetUrl": {"S": ""},
                    },
                ]
            }
        ]
        mock_paginator.paginate.return_value = mock_page_iterator
        mock_dynamodb_client.get_paginator.return_value = mock_paginator

        result = get_current_routing_table()

        expected = {
            "gcc-trunk": {
                "queueName": "prod-compilation-queue",
                "queueEnvironment": "",
                "environment": "prod",
                "lastUpdated": "2025-01-01T00:00:00",
                "routingType": "queue",
                "targetUrl": "",
                "compositeKey": "gcc-trunk",
            },
            "nvcc-12": {
                "queueName": "gpu-compilation-queue",
                "queueEnvironment": "",
                "environment": "prod",
                "lastUpdated": "2025-01-01T00:00:00",
                "routingType": "queue",
                "targetUrl": "",
                "compositeKey": "nvcc-12",
            },
        }

        self.assertEqual(result, expected)

    def test_calculate_routing_changes(self):
        """Test calculation of routing changes."""
        current_compilers = {
            "gcc-trunk": {"id": "gcc-trunk", "exe": "/usr/bin/gcc"},
            "clang-trunk": {"id": "clang-trunk", "exe": "/usr/bin/clang"},
            "nvcc-12": {"id": "nvcc-12", "exe": "/usr/local/cuda/bin/nvcc", "remote": {"target": "gpu"}},
        }

        existing_table = {
            "gcc-trunk": {
                "queueName": "prod-compilation-queue",
                "environment": "prod",
                "routingType": "queue",
                "targetUrl": "",
                "compositeKey": "prod#gcc-trunk",
            },
            "old-compiler": {
                "queueName": "prod-compilation-queue",
                "environment": "prod",
                "routingType": "queue",
                "targetUrl": "",
                "compositeKey": "prod#old-compiler",
            },
        }

        items_to_add, items_to_delete, items_to_update = calculate_routing_changes(
            current_compilers, existing_table, "prod"
        )

        # Should add clang-trunk and nvcc-12
        self.assertEqual(len(items_to_add), 2)
        self.assertIn("clang-trunk", items_to_add)
        self.assertIn("nvcc-12", items_to_add)

        # Should delete old-compiler (composite key format)
        self.assertEqual(items_to_delete, {"prod#old-compiler"})

        # Should not update gcc-trunk (unchanged)
        self.assertEqual(len(items_to_update), 0)

    def test_calculate_routing_changes_moves_an_old_remote_row_to_its_queue(self):
        current_compilers = {
            "nvcc-12": {
                "id": "nvcc-12",
                "exe": "/dev/null",
                "remote": {"target": "https://godbolt.org", "path": "/gpu/api/compiler/nvcc-12/compile"},
            },
        }
        existing_table = {
            "nvcc-12": {
                "queueName": "",
                "environment": "prod",
                "routingType": "url",
                "targetUrl": "https://godbolt.org/gpu/api/compiler/nvcc-12/compile",
            },
        }

        _, _, items_to_update = calculate_routing_changes(current_compilers, existing_table, "prod")

        self.assertEqual(items_to_update["nvcc-12"]["queueName"], "gpu-compilation-queue")
        self.assertEqual(items_to_update["nvcc-12"]["queueEnvironment"], "gpu")
        self.assertEqual(items_to_update["nvcc-12"]["routingType"], "queue")

    @patch("lib.compiler_routing.dynamodb_client")
    def test_batch_write_items_success(self, mock_dynamodb_client):
        """Test successful batch write operation."""
        items_to_write = {
            "gcc-trunk": {
                "compilerId": "prod#gcc-trunk",
                "queueName": "prod-compilation-queue",
                "queueEnvironment": "",
                "environment": "prod",
                "lastUpdated": "2025-01-01T00:00:00",
                "routingType": "queue",
                "targetUrl": "",
            }
        }

        mock_dynamodb_client.batch_write_item.return_value = {"UnprocessedItems": {}}

        batch_write_items(items_to_write)

        # Verify the call was made with correct format
        mock_dynamodb_client.batch_write_item.assert_called_once()
        call_args = mock_dynamodb_client.batch_write_item.call_args[1]
        self.assertIn("RequestItems", call_args)
        self.assertIn("CompilerRouting", call_args["RequestItems"])

    @patch("lib.compiler_routing.dynamodb_client")
    def test_batch_delete_items_success(self, mock_dynamodb_client):
        """Test successful batch delete operation."""
        items_to_delete = {"old-compiler-1", "old-compiler-2"}

        mock_dynamodb_client.batch_write_item.return_value = {"UnprocessedItems": {}}

        batch_delete_items(items_to_delete)

        # Verify the call was made
        mock_dynamodb_client.batch_write_item.assert_called_once()
        call_args = mock_dynamodb_client.batch_write_item.call_args[1]
        self.assertIn("RequestItems", call_args)
        self.assertIn("CompilerRouting", call_args["RequestItems"])

    @patch("lib.compiler_routing.dynamodb_client")
    def test_lookup_compiler_queue_found(self, mock_dynamodb_client):
        """Test successful compiler queue lookup."""
        mock_dynamodb_client.get_item.return_value = {
            "Item": {"compilerId": {"S": "gcc-trunk"}, "queueName": {"S": "prod-compilation-queue"}}
        }

        result = lookup_compiler_queue("gcc-trunk")
        self.assertEqual(result, "prod-compilation-queue")

    @patch("lib.compiler_routing.dynamodb_client")
    def test_lookup_compiler_queue_not_found(self, mock_dynamodb_client):
        """Test compiler queue lookup when not found."""
        mock_dynamodb_client.get_item.return_value = {}

        result = lookup_compiler_queue("nonexistent-compiler")
        self.assertIsNone(result)

    @patch("lib.compiler_routing.get_current_routing_table")
    def test_get_routing_table_stats(self, mock_get_table):
        """Test routing table statistics calculation."""
        mock_get_table.return_value = {
            "gcc-trunk": {
                "environment": "prod",
                "queueName": "prod-compilation-queue",
                "routingType": "queue",
            },
            "clang-trunk": {
                "environment": "staging",
                "queueName": "staging-compilation-queue",
                "routingType": "queue",
            },
            "nvcc-12": {
                "environment": "prod",
                "queueName": "gpu-compilation-queue",
                "routingType": "queue",
            },
        }

        result = get_routing_table_stats()

        self.assertEqual(result["total_compilers"], 3)
        self.assertEqual(result["environment_count"], 2)
        self.assertIn("prod", result["environments"])
        self.assertIn("staging", result["environments"])
        self.assertEqual(result["queue_distribution"]["prod-compilation-queue"], 1)
        self.assertEqual(result["queue_distribution"]["staging-compilation-queue"], 1)
        self.assertEqual(result["queue_distribution"]["gpu-compilation-queue"], 1)
        self.assertEqual(result["routing_types"]["queue"], 3)

    def test_get_environment_routing_strategy(self):
        """Test environment routing strategy lookup."""
        # Test configured environments
        self.assertEqual(get_environment_routing_strategy("prod"), "queue")
        self.assertEqual(get_environment_routing_strategy("winprod"), "queue")
        self.assertEqual(get_environment_routing_strategy("aarch64prod"), "url")
        self.assertEqual(get_environment_routing_strategy("staging"), "queue")

        # Test unknown environment defaults to queue
        self.assertEqual(get_environment_routing_strategy("unknown"), "queue")

    def test_construct_environment_url(self):
        """Test environment URL construction."""
        # Test production environment
        url = construct_environment_url("gcc-trunk", "prod", False)
        self.assertEqual(url, "https://godbolt.org/api/compiler/gcc-trunk/compile")

        # Test cmake endpoint
        url = construct_environment_url("gcc-trunk", "prod", True)
        self.assertEqual(url, "https://godbolt.org/api/compiler/gcc-trunk/cmake")

        # Test non-production environment
        url = construct_environment_url("gcc-trunk", "staging", False)
        self.assertEqual(url, "https://godbolt.org/staging/api/compiler/gcc-trunk/compile")

    def test_generate_routing_info_queue(self):
        """Test routing info generation for queue routing."""
        compiler_data = {"id": "gcc-trunk", "exe": "/usr/bin/gcc"}

        # Test queue routing environment
        result = generate_routing_info(compiler_data, "prod")
        expected = {
            "queueName": "prod-compilation-queue",
            "queueEnvironment": "",
            "routingType": "queue",
            "targetUrl": "",
        }
        self.assertEqual(result, expected)

    def test_generate_routing_info_url(self):
        """Test routing info generation for URL routing."""
        compiler_data = {"id": "gcc-trunk", "exe": "/usr/bin/gcc"}

        # Test URL routing environment
        result = generate_routing_info(compiler_data, "aarch64prod")
        expected = {
            "queueName": "",
            "queueEnvironment": "",
            "routingType": "url",
            "targetUrl": "https://godbolt.org/aarch64prod/api/compiler/gcc-trunk/compile",
        }
        self.assertEqual(result, expected)

    @patch("lib.compiler_routing.dynamodb_client")
    def test_lookup_compiler_routing_found(self, mock_dynamodb_client):
        """Test successful compiler routing lookup."""
        mock_dynamodb_client.get_item.return_value = {
            "Item": {
                "compilerId": {"S": "prod#msvc-19"},
                "queueName": {"S": "winprod-compilation-queue"},
                "queueEnvironment": {"S": "winprod"},
                "environment": {"S": "prod"},
                "routingType": {"S": "queue"},
                "targetUrl": {"S": ""},
            }
        }

        result = lookup_compiler_routing("msvc-19", "prod")
        expected = {
            "queueName": "winprod-compilation-queue",
            "queueEnvironment": "winprod",
            "environment": "prod",
            "routingType": "queue",
            "targetUrl": "",
        }
        self.assertEqual(result, expected)

    @patch("lib.compiler_routing.dynamodb_client")
    def test_lookup_compiler_routing_url_type(self, mock_dynamodb_client):
        """Test compiler routing lookup for URL routing."""
        mock_dynamodb_client.get_item.return_value = {
            "Item": {
                "compilerId": {"S": "winprod#msvc-19"},
                "queueName": {"S": ""},
                "environment": {"S": "winprod"},
                "routingType": {"S": "url"},
                "targetUrl": {"S": "https://godbolt.org/winprod/api/compiler/msvc-19/compile"},
            }
        }

        result = lookup_compiler_routing("msvc-19", "winprod")
        expected = {
            "queueName": "",
            "queueEnvironment": "",
            "environment": "winprod",
            "routingType": "url",
            "targetUrl": "https://godbolt.org/winprod/api/compiler/msvc-19/compile",
        }
        self.assertEqual(result, expected)

    @patch("lib.compiler_routing.dynamodb_client")
    def test_lookup_compiler_routing_not_found(self, mock_dynamodb_client):
        """Test compiler routing lookup when not found."""
        # Mock both composite key and fallback attempts to return empty
        mock_dynamodb_client.get_item.return_value = {}

        result = lookup_compiler_routing("nonexistent-compiler", "prod")
        self.assertIsNone(result)

    @patch("lib.compiler_routing.fetch_discovery_compilers")
    @patch("lib.compiler_routing.get_current_routing_table")
    @patch("lib.compiler_routing.batch_write_items")
    @patch("lib.compiler_routing.batch_delete_items")
    def test_update_compiler_routing_table_success(
        self, mock_batch_delete, mock_batch_write, mock_get_table, mock_fetch_discovery
    ):
        """Test successful routing table update."""
        mock_fetch_discovery.return_value = {"gcc-trunk": {"id": "gcc-trunk"}}
        mock_get_table.return_value = {"old-compiler": {"environment": "prod"}}

        result = update_compiler_routing_table("prod")

        # Should call batch operations
        mock_batch_write.assert_called_once()
        mock_batch_delete.assert_called_once()

        # Should return change counts
        self.assertIn("added", result)
        self.assertIn("updated", result)
        self.assertIn("deleted", result)

    @patch("lib.compiler_routing.fetch_discovery_compilers")
    @patch("lib.compiler_routing.get_current_routing_table")
    @patch("lib.compiler_routing.batch_write_items")
    @patch("lib.compiler_routing.batch_delete_items")
    def test_update_compiler_routing_table_dry_run(
        self, mock_batch_delete, mock_batch_write, mock_get_table, mock_fetch_discovery
    ):
        """Test dry-run mode for routing table update."""
        mock_fetch_discovery.return_value = {"gcc-trunk": {"id": "gcc-trunk"}}
        mock_get_table.return_value = {"old-compiler": {"environment": "prod"}}

        result = update_compiler_routing_table("prod", dry_run=True)

        # Should not call batch operations in dry-run mode
        mock_batch_write.assert_not_called()
        mock_batch_delete.assert_not_called()

        # Should still return change counts
        self.assertIn("added", result)
        self.assertIn("updated", result)
        self.assertIn("deleted", result)


def test_compilers_by_id_skips_entries_without_an_id():
    assert compilers_by_id([{"id": "g151"}, {"id": ""}, {"exe": "/bin/x"}]) == {"g151": {"id": "g151"}}


def test_compilers_by_id_lists_a_compiler_under_its_aliases():
    new = {"id": "new", "alias": ["old", "older"]}
    assert compilers_by_id([new]) == {"new": new, "old": new, "older": new}


def test_compilers_by_id_prefers_a_real_id_to_an_alias():
    real, other = {"id": "real"}, {"id": "other", "alias": ["real"]}
    for compilers in ([real, other], [other, real]):
        assert compilers_by_id(compilers) == {"real": real, "other": other}


def test_compilers_by_id_rejects_a_reply_that_is_not_a_list_of_objects():
    for reply in ([None], {"id": "g151"}, ["g151"], 3):
        with pytest.raises(CompilerRoutingError, match="not a list of objects"):
            compilers_by_id(reply)


def test_fetch_compilers_from_instance_reports_a_malformed_reply_as_a_routing_error():
    response = MagicMock()
    response.json.return_value = [None]
    with (
        patch("lib.compiler_routing.requests.get", return_value=response),
        pytest.raises(CompilerRoutingError),
    ):
        fetch_compilers_from_instance("10.0.0.1", "staging")


if __name__ == "__main__":
    unittest.main()
