"""Scientific image preparation for MicroFig Studio."""


def app_version() -> str:
    """The installed package version. Empty for a source checkout that was never installed."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("microfig-studio")
    except PackageNotFoundError:
        return ""
