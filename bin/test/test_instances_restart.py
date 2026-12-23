from unittest.mock import MagicMock, patch

from lib.cli.instances import wait_for_healthok


def fake_ssh(status: int, stdout: str) -> MagicMock:
    process = MagicMock(returncode=status)
    process.__enter__.return_value = process
    process.communicate.return_value = (stdout, "")
    return process


@patch("lib.cli.instances.time.sleep")
@patch("lib.ssh.running_on_ec2", return_value=True)
@patch("lib.ssh.subprocess.Popen")
def test_wait_for_healthok_keeps_polling_while_nothing_answers(mock_popen, _mock_on_ec2, mock_sleep):
    curl_could_not_connect = fake_ssh(7, "")
    mock_popen.side_effect = [curl_could_not_connect, curl_could_not_connect, fake_ssh(0, "Everything is awesome\n")]

    wait_for_healthok(MagicMock())

    assert mock_popen.call_count == 3
    assert mock_sleep.call_count == 2
