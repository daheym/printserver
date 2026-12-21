# Manual duplex on the two HP queues

For a PDF, use **two one-sided jobs**. Print the backs first, reload the sheets, then print the fronts. Both queues already support the page selection needed for this. You can also use an application's even/odd and reverse-order controls if it has them.

| Queue | Installed driver | First pass | Reload for second pass |
| --- | --- | --- | --- |
| `HP_Laserjet_2100TN` | hpcups 3.22.10, duplexer set to absent | Even pages in ascending order, rear bin open | Tray 1, blank side up, top edge in first, rear bin closed |
| `HP_LaserJet_CP1525N` | CP1520 series PostScript, no duplex setting | Even pages in reverse order, normal output bin | Tray 2, blank side up, top edge at the back |

The 2100TN's `OptionDuplex` describes hardware. Leave it set to `False`. Neither queue's driver offers a manual reload prompt. The CP1525N's manual feed setting selects a paper source.

## Check with two sheets

Use [duplex-check.pdf](duplex-check.pdf) from the project directory on the Pi. The commands below print real jobs. Choose the section for **one** printer and run each command separately. Use plain A4, portrait, one copy, long-edge binding. Keep the queue clear until both passes finish so another job cannot take your reloaded sheets.

### HP LaserJet 2100TN

1. Open the **rear output bin**. Leave Tray 1 empty and supply plain paper from the cassette. Print pages 2 and 4.

   ```sh
   lp -d HP_Laserjet_2100TN -o media=A4 -o sides=one-sided -o page-set=even -o outputorder=normal docs/duplex-check.pdf
   ```

2. Wait until both sheets come out. Turn the stack over as a unit, side to side. Load **Tray 1** with page 2's sheet on top, printed faces down, arrows pointing into the printer. **Close the rear bin**.
3. Print pages 1 and 3. `MPTray` is the installed driver's multipurpose source. Confirm that the printer takes paper from Tray 1.

   ```sh
   lp -d HP_Laserjet_2100TN -o media=A4 -o sides=one-sided -o InputSlot=MPTray -o page-set=odd -o outputorder=normal docs/duplex-check.pdf
   ```

See the [HP LaserJet 2100 series user guide, printed pages 40–41](https://descargas.grancanaria.com/interno/Manuales%20impresoras%20y%20multifuncion/Impresoras/HP/Laserjet%202100/HP_2100.pdf#page=52) for the rear-bin method and binding directions.

### HP LaserJet CP1525N

1. Use the normal top output bin and Tray 2. Print pages 4 and 2, in that order.

   ```sh
   lp -d HP_LaserJet_CP1525N -o media=A4 -o sides=one-sided -o InputSlot=Tray2 -o page-set=even -o outputorder=reverse docs/duplex-check.pdf
   ```

2. Wait for both sheets. Remove the unused paper from **Tray 2**. Keep the printed stack face down, page 2's sheet on top. The blank sides should face up with the arrows pointing to the back of the tray.
3. Print pages 1 and 3, then put the unused paper back.

   ```sh
   lp -d HP_LaserJet_CP1525N -o media=A4 -o sides=one-sided -o InputSlot=Tray2 -o page-set=odd -o outputorder=normal docs/duplex-check.pdf
   ```

HP's [paper orientation table](https://h10032.www1.hp.com/ctg/Manual/c01945700.pdf#page=61) and [Windows reload diagram](https://h10032.www1.hp.com/ctg/Manual/c01945700.pdf#page=76) agree on the blank side facing up. The [Mac instructions](https://h10032.www1.hp.com/ctg/Manual/c01945700.pdf#page=45) conflict with these. The steps above follow the tray table for ordinary one-sided CUPS jobs. Reverse order on the first pass puts page 2 on top of the face-down stack.

## Check the result

- Flip each sheet like a book. Pages **1 and 2** should share one sheet and **3 and 4** the other. The arrows on both faces should point to the same edge.
- If the backs are upside down, rotate the stack 180 degrees in the tray next time, keeping the same face up. If the pairs are wrong, check that the sheet bearing page 2 feeds first, followed by 4, 6, and so on.
- For a longer PDF, replace the path in both commands. For an **odd page count**, put one blank sheet **under** the reloaded stack for the last front. For a single page, print normally.
- The Pi's `pdftopdf` filter was checked offline with both installed PPDs. A five-page PDF produced 2, 4 in normal even mode, 4, 2 in reverse even mode and 1, 3, 5 in normal odd mode. Physical feed direction and tray selection still need the two-sheet check.

## If you want a dashboard button

A PDF-only workflow could show the model-specific reload step, wait for **Print second side**, then submit the odd pages. Have it check the queue again before the second pass and allow cancellation. For shared use, reserve the printer during reloading, limit access to the submitting user and expire abandoned documents. Avoid holding a second job indefinitely in CUPS because this project's power monitor treats jobs listed by `lpstat -o` as activity.

For Windows clients using Samba, first check the application's even/odd options or the HP driver's manual duplex setting. A client may already have converted its document to printer commands before the Pi sees it. A PDF workflow on the Pi needs the original PDF. The existing USB backend can remain unchanged.

See [CUPS print options](https://www.cups.org/doc/options.html) and the [lp manual](https://www.cups.org/doc/man-lp.html) for job options and holding or releasing jobs.
