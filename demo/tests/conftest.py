def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", help="Exercise the running demo stack and reset its pool fault")
