
def build_workflow():
    """Backward-compatible entry point for the one generic collaborative workflow."""
    from graph.generic_workflow import build_generic_workflow

    return build_generic_workflow()
