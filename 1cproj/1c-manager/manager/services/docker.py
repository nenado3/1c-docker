"""Низкоуровневое взаимодействие с Docker CLI."""
import subprocess

_config = {}
def configure(config):
    global _config
    _config = config

def detect_docker():
    for cmd in (["docker"], ["sudo", "-n", "docker"]):
        try:
            if subprocess.run(cmd + ["info"], capture_output=True, timeout=20).returncode == 0:
                return cmd
        except Exception:
            pass
    return None


def dk(*args, timeout=40):
    if not _config["docker"]:
        raise RuntimeError("Docker недоступен: добавьте пользователя в группу docker "
                           "(sudo usermod -aG docker $USER, затем перезайдите) или запустите панель от root")
    return subprocess.run(_config["docker"] + list(args), capture_output=True, text=True,
                          errors="replace", timeout=timeout)
