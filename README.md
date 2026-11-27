# Photo sorter

Sorts the photos and videos in a folder into folders by what they show, then by month. It runs on
this Windows computer, shows you what it would do before anything moves, and can undo a sort. It
never deletes a photo or video, and it never sends one anywhere.

Adapted from an MIT-licensed project; see `LICENSE`.

## Before you rely on it

- **Accuracy on real photos is untested.** It has only been tried on drawn sample pictures. Expect
  some pictures in the wrong folder.
- **Try it small first:** make a copy of one photo folder, choose the copy, and tick
  **Try 200 files first**. Look through the preview before you move anything. With that box ticked,
  **Move files** moves only those 200; untick it and sort again for the rest.
- **Only strongly blurred shots are detected**, and many of those are missed too. A blurry photo
  will often sit in a normal folder.
- **Photos over about 179 megapixels are left in place** (listed as "could not be opened as a
  picture"). Some phones' largest photo mode is above this.
- **Files that are only online in OneDrive are skipped.** They are not opened or downloaded. To
  include them, right-click the folder in File Explorer, choose **Always keep on this device**,
  wait for the download, then choose the folder again.
- **Nothing crosses OneDrive.** The folder you sort and the sorted folder must be on the same drive,
  and either both inside the same OneDrive (or SharePoint) folder or both outside any. So you will
  have one sorted folder for OneDrive photos and another for photos kept only on this computer.

## Set up (once)

You need Windows, Python 3.14 (64-bit, from python.org) and an internet connection.

1. Open the folder that holds this file in File Explorer.
2. Click the address bar, type `powershell` and press Enter.
3. Run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File setup.ps1
   ```

   The `Bypass` part applies to this one run only; it changes no setting on your computer.

Setup installs the packages into a `.venv` folder here, checks the model runtime, downloads the
labelling model (about 156 MB) into `models`, and prepares the folder list. Nothing is installed
system-wide. You can run it again at any time; it only fetches what is missing.

If it says the model runtime is not the checked copy, stop there and ask for help. Do not try to get
around the check.

## Sort

1. Double-click `start.bat`. The app appears in your web browser. No other window stays open.
   To close the app, press **Quit** at the top of the page. If you only closed the browser tab,
   double-click `start.bat` again to get the page back.
2. **Choose folder:** the photos to sort. Photos from a phone must first be copied into a normal
   folder on this computer; the app does not read the phone.
3. Choose where the sorted folders should go. The app suggests one.
4. Press **Start**. This only reads your files.
5. Check the preview. Every folder that would get files is a stack of its own pictures, with its name
   and count; point at a stack to fan it out, click it (or tab to it and press Enter) to look inside.
   **Details** shows how many go into each month, the copies and blurry shots, the guesses it is
   unsure of, and the files it will leave alone. Click a picture to send it to a different folder.
   On a computer whose graphics cannot show the stacks, the folders appear as flat cards instead.
6. Press **Move files** when you are happy. Until then nothing has moved.

The result looks like this:

```
<sorted folder>\
  Selfies\2026-03\...
  Documents and receipts\Unknown date\...
  _Review\duplicates\...
  _Review\blurry\...
```

- Exact copies and extra shots of the same moment go to `_Review\duplicates`, blurry shots to
  `_Review\blurry`. Look through them yourself; what to delete is your decision.
- The month comes from the photo itself, a Google Takeout `.json` file beside it, or the file name.
  Without any of these it goes to `Unknown date`.
- Videos, documents, memes, screenshots and PNG pictures are only set aside when they are exact
  copies.
- A later sort can use the same sorted folder. Files already there are not moved again. A copy that
  is only under `_Review` there does not count, so a new one is sorted as usual.
- **Edit folders** changes the folder names and what belongs in each.

## Undo

Press **Undo this sort** after a move, or open **History** later. Sorts are undone newest first. Each
file goes back where it was. A file that you have changed or moved since stays where it is and is
listed. Nothing is overwritten. If a move or undo was cut off (power cut, closed window), start the
app again and look at History.

Renaming or moving files or the sorted folder yourself makes it harder to undo, so do your undo
first.

## What is left alone

These stay where they are, and the preview lists them or counts them:

- files only online in OneDrive;
- files open in another program, unreadable files, and pictures that cannot be opened;
- hidden and system files, and names starting with a dot;
- shortcuts and links;
- program folders, code project folders, folders ending in `(sorted)`, and other sync folders;
- tiny images such as icons (both sides under 200 pixels);
- the partner of a skipped file (the two halves of a Live Photo, or a photo and its `.json` file),
  so that they stay together.

Files that are not photos or videos are never touched, apart from the Google Takeout `.json` files,
which travel with their photo.

You cannot choose a whole drive, a network folder, a Windows or program folder, or the top folder of
OneDrive. Choose a folder inside it.

## Privacy and its limits

- The labelling model runs on this computer. After setup the app makes no internet requests.
- The model runtime's reporting is switched off. Windows itself may still record that it started,
  depending on your Windows diagnostic settings.
- The page is only reachable from this computer. Other programs running on this computer are trusted
  and could reach it while it is open.
- Small previews of your photos, their labels and the undo history are stored in
  `%LOCALAPPDATA%\PhotoSorter`. **Deleting that folder removes the ability to undo.**
- If a sorted folder is inside OneDrive, OneDrive syncs the moves as usual.

## If something goes wrong

- "Port 8765 is in use by another program": close that program, or restart the computer.
- A sort that stops shows a message on the page; details are in
  `%LOCALAPPDATA%\PhotoSorter\logs`.

## For development

Sample pictures to try it with: `.venv\Scripts\python.exe -B scripts\demo.py <new empty folder>`.
Tests: `.venv\Scripts\python.exe -B -m unittest discover -s tests -t . -v`.
