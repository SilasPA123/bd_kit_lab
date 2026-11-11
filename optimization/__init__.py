"""optimization: successive rounds of interface redesign (SolubleMPNN) and re-prediction (AF3 / ESMFold2) with a built-in quality monitor.

    from optimization.engine import Engine
    from optimization.backends.plain import PlainBackend      # or any subclass of backends.base.Backend

    eng = Engine.init("runs/my_binder", config_dict, PlainBackend(submit=True))
    eng.run()                       # 5 rounds by default; resumable: call again later
    eng.extend(10)                  # raise the budget and keep sweeping
    print(eng.status_text()); eng.shortlist(5)

Standard library only (no numpy). Copy this whole folder into another pipeline and implement `backends/base.Backend` for it.
"""
__version__ = "1.0"
