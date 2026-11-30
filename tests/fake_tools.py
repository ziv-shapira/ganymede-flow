"""Host tools used by test_interp. Record calls so tests can assert what actually ran."""
WRITES, DELETES = [], []
FLAKY = {"armed": True}


def write(path, data):
    WRITES.append((path, data))


def read(path):
    return "contents of " + path


def delete(path):
    DELETES.append(path)


def flaky(path, data):
    """The process 'dies' during the first call, before any result can be recorded."""
    if FLAKY["armed"]:
        FLAKY["armed"] = False
        raise KeyboardInterrupt
    WRITES.append((path, data))
