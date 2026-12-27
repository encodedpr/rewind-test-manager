"""ReactOS LiveCD language selection and Run/Install menu."""


def test_language_dialog_to_run_install(installer):
    hv, reader = installer
    reader.wait(hv, "language", timeout=180)
    hv.send_keys("ENTER")
    reader.wait(hv, "menu")
