"""ReactOS stage one, from LiveCD to active file copying."""


def test_install_stage1_reaches_file_copy(installer):
    hv, reader = installer
    reader.wait(hv, "language", timeout=180)
    hv.send_keys("ENTER")
    reader.wait(hv, "menu")
    hv.send_keys("ALT", "i")
    reader.wait(hv, "welcome")
    hv.send_keys("ALT", "n")
    reader.wait(hv, "install_type")
    hv.send_keys("ALT", "n")
    reader.wait(hv, "devices")
    # Move off the device combo before activating Next.
    hv.send_keys("F6")
    hv.send_keys("ENTER")
    reader.wait(hv, "partition", consecutive=2)
    hv.send_keys("ALT", "n")
    reader.wait(hv, "format", consecutive=2)
    hv.send_keys("HOME")
    hv.send_keys("DOWN")
    hv.send_keys("TAB")
    hv.send_keys("TAB")
    reader.wait(hv, "fat32", consecutive=2)
    hv.send_keys("ENTER")
    reader.wait(hv, "summary", consecutive=2)
    hv.send_keys("SPACE")
    reader.wait(hv, "confirmed", consecutive=2)
    hv.send_keys("ALT", "i")
    reader.wait(hv, "copying", timeout=180)
