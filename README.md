# OBD Scan

A Windows app that reads check-engine codes and live data from a car, records a drive to a CSV file, and keeps a garage of vehicle profiles. Connecting reads the VIN when the car reports one, names the profile, and can push saved drive logs to a separate GitHub branch without disturbing the laptop updater.

## First time on a computer

1. Double-click `Install-OBD-Scan.bat`.
2. Wait until it says **All set! You can now use the OBD Scan icon on your Desktop.**
3. Plug in the OBD cable, turn the key to ON, and open **OBD Scan** on the Desktop.

The installer puts the program in your user folder at `OBD-Scan`. It does not need a separate copy of the source code.

## Driving with no internet

Open the Desktop icon as usual. If the laptop is not on Wi-Fi, the app starts immediately and does not try to update. Drive logs, the vehicle garage, and the saved cable port stay on that laptop. An update never replaces them.

## Automatic updates on Wi-Fi

When the laptop can reach GitHub and nobody has uncommitted edits in the program folder, the launcher downloads new code before the app opens. If the list of Python pieces changed, it installs those too. It never uploads anything.

If you have local edits that are not committed, it skips the update so those edits are not overwritten. Commit or set them aside when you want updates again.

## Changing the program with an AI

1. In the `OBD-Scan` folder, create a branch (`git checkout -b my-change`).
2. Let the AI edit on that branch and commit there.
3. Push the branch (`git push -u origin my-change`) and open a pull request on GitHub.
4. Do not commit the `logs` folder, CSV recordings, or `garage.json`. Those are personal to each laptop and are already ignored.

Merge the pull request on GitHub. The next time either laptop is on Wi-Fi and opens OBD Scan, it will download that update.
