# Manual duplex from Windows

Use the normal Windows print dialog with either HP queue. The Pi sends the fronts, waits for you to reload the paper, then sends the backs. The Lexmark uses its own backend. All three printers retain their usual one-sided defaults.

## First print

1. Open the [four-page check PDF](duplex-check.pdf). Use two sheets of plain A4 paper. Leave the 2100TN's rear bin closed so sheets collect face down in the top bin.
2. Select **HP LaserJet CP1525N** or **HP LaserJet 2100TN** on the Pi. Choose **Print on both sides → Flip on long edge** in the application's print settings. Use one copy and one page per side. In Word, choose the standard duplex option. Word's separate manual mode would split the job itself.
3. Open the [print dashboard](http://raspberrypi.local:5000/) on your phone or computer. Refresh any tab that was already open when the feature was installed. The dashboard checks for reload requests every four seconds.
4. **Wait until every front has come out.** The USB transfer can finish before the printer finishes feeding paper. For this test you should see pages 1 and 3. Keep the stack face down with page 3's sheet on top.
5. Reload using the table below. Click **Continue printing** on the card for your printer and job number. To abandon the job, remove any reloaded paper before clicking **Cancel job** so the next job gets clean paper.

| Printer | Where to put the sheets | Long edge, portrait | Short edge, portrait |
| --- | --- | --- | --- |
| LaserJet CP1525N | Tray 2, printed side down, on top of any unused sheets | Top edge toward the back of the tray | Bottom edge toward the back |
| LaserJet 2100TN | Tray 1, the folding multipurpose tray, printed side down | Top edge toward the printer | Bottom edge toward the printer |

For landscape pages, use the physical sheet's feed direction. Keeping the face-down stack in the same orientation as it left the top bin is the starting point for long-edge printing. Rotate the stack in its plane by 180 degrees for short-edge printing.

The backs print in reverse order, 4 then 2. Turn the sheets like a book for the long-edge test. Pages 1/2 and 3/4 should be paired with the arrows pointing to the same edge. If the backs are upside down, rotate the stack 180 degrees next time while keeping it face down. If the pairs are wrong, check which sheet feeds first.

- For an odd number of pages, **set aside the last printed front** before reloading. Its back stays blank. One-page jobs need no confirmation.
- For multiple copies, reload once per copy. Keep enough blank paper in the regular cassette for the next copy.
- Other jobs on the same queue wait. The power monitor sees a pending job throughout and the dashboard blocks power-off during the reload. CUPS cancellation or its job time limit can end a waiting job. Avoid restarting CUPS or the Pi mid-job, since the scheduler may start a job over.
- Anyone with access to this trusted-LAN dashboard can release or cancel a waiting job. Check the printer and job number before continuing.

## If Windows still offers only one-sided printing

Close and reopen the print dialog and check **Printing preferences** for the selected HP queue. In Edge, Ctrl+Shift+P opens the Windows system dialog. The CP1525N used to advertise one-sided printing only. If Windows has retained that capability list, rediscover the shared printer on the Pi or add it by IPP URL and verify it before removing an older connection.

- `ipp://raspberrypi.local:631/printers/HP_LaserJet_CP1525N`
- `ipp://raspberrypi.local:631/printers/HP_Laserjet_2100TN`

In Windows PowerShell, check the capabilities that Windows sees.

```powershell
Add-Type -AssemblyName System.Printing
Add-Type -AssemblyName ReachFramework
$server = New-Object System.Printing.LocalPrintServer
$server.GetPrintQueues() |
    Where-Object { $_.Name -like '*HP*' } |
    ForEach-Object {
        [PSCustomObject]@{
            Printer = $_.Name
            Duplex = $_.GetPrintCapabilities().DuplexingCapability -join ', '
        }
    }
```

Look for `TwoSidedLongEdge` and `TwoSidedShortEdge`. The built-in Microsoft IPP Class Driver uses standard duplex choices. Confirmation takes place on the dashboard.

## Installation and maintenance

The installer targets the two queue names above with the CP1520 PostScript and 2100 hpcups PPDs and the project's `always-available` backend. It requires the existing CUPS filters, qpdf, Python 3 and systemd. The dashboard account needs membership in `lpadmin` or root access to the reload sockets. Run from the project root when both queues are idle.

```sh
sudo apt-get install qpdf
sudo scripts/install_manual_duplex.sh
sudo systemctl restart web-dashboard
```

The installer saves the original PPDs and backend in `/var/backups/printserver-duplex`. Re-run it after changing the filter or backend. To restore the saved drivers and backend with the queues idle, use `sudo scripts/install_manual_duplex.sh restore`. This restores the original PPD defaults as well.

The extra CUPS filter accepts PDF and jobs CUPS converts to PDF, including PWG Raster. It applies page selection and layout before splitting with qpdf. Each pass is rendered with hardware duplex off. Jobs bypassing PDF conversion, including raw printer-language submissions, are unsuitable for manual duplex. Use the IPP queue. Keep the 2100TN's **Duplexer Installed** setting off.

The backend retains one CUPS job and one queue slot. It holds private temporary printer data and opens a local socket under `/run/printserver-duplex` for each wait. A confirmation is valid only for the matching queue, job and copy. A failed transfer cancels the duplex job to avoid automatically reprinting fronts. The same printer's subsequent jobs can then start.

Run the offline checks with `venv/bin/python -m unittest test_manual_duplex test_power_gated_backend`. They do not send anything to a printer. To print a real calibration job from the Pi instead of Windows, run one of these commands, then follow the dashboard instructions.

```sh
lp -d HP_LaserJet_CP1525N -o media=A4 -o sides=two-sided-long-edge docs/duplex-check.pdf
lp -d HP_Laserjet_2100TN -o media=A4 -o sides=two-sided-long-edge docs/duplex-check.pdf
```

## Model references

The [CP1520 series paper orientation table](https://h10032.www1.hp.com/ctg/Manual/c01945700.pdf#page=61) and [Windows reload diagram](https://h10032.www1.hp.com/ctg/Manual/c01945700.pdf#page=76) show the printable side facing up in Tray 2. The [2100 series guide](https://descargas.grancanaria.com/interno/Manuales%20impresoras%20y%20multifuncion/Impresoras/HP/Laserjet%202100/HP_2100.pdf#page=52) describes Tray 1 and both binding directions. The 2100 uses PCL source 4 for Tray 1, which this hpcups PPD calls `Lower`. See the [HP PCL source table](https://www.hp.com/ctg/Manual/bpl13206.pdf#page=168).
