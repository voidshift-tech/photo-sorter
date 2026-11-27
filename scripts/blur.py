"""Which photos are blurry.

A photo is blurry when the scan's sharpness (media.sharpness) is above 0 and under
BLUR_THRESHOLD: enough of it has the contrast to be judged, and even the crispest of that is soft.
Missing a blurry shot costs little; setting a good one aside hides it.

How BLUR_THRESHOLD was set: generated pictures 4032, 1600 and 800 wide, each blurred (Gaussian,
or camera shake) before sensor noise was added, then saved as JPEG. Two sets of scenes, the
second holding ones meant to fool the measure: horizons, stripes, a small subject in focus
against a soft background, soft clouds. No sharp picture of those sets is called blurry.

On a third set, generated separately from both lots of scenes:
    sharp pictures called blurry                                      0 of 288, lowest value 0.69
    detailed or sharp-subject scenes, blur radius 4, 6 or 10 pixels   24 %
        the same where that is 1 pixel or more at 512                 29 %
    the same scenes, camera shake of 16 or 32 pixels                  7 %
    all scenes, blur radius 4, 6 or 10 pixels                         17 %
The plain variance of the Laplacian, used before, caught 0, 0, 0 and 1.5 % of these.

What is missed: any picture with under 4 % of its tiles judged, which takes in many blurred ones,
since blur removes the contrast the measure needs; a radius of 4 pixels in a 4032 wide photo, half
a pixel at 512; most shake, since the edges along it stay crisp; and skies, walls, fog and faint or
dim scenes.

A sharp photo can still be set aside when its crisp detail is too faint to be judged and soft,
contrasty areas cover 4 % of it or more. Two shots of such a scene then measure alike, and the
blurred one may be the one kept as the best of a similar group.

Two exemptions stay for a picture that has enough judged tiles and is still nearly black or nearly
one tone, such as many tiny soft points, like stars or specks, spread widely over it. The record
does not say how dark or how varied a picture is, so a candidate is opened again.
"""
import numpy as np

import dupes
import media

BLUR_THRESHOLD = 0.5

_BLACK = 32  # nearly black: 99 pixels in 100 are darker than this, out of 255
_ONE_TONE = 24  # nearly one tone: the middle 98 in 100 greys span less than this
_SIDE = 512


def _can_judge(path: str) -> bool:
    """False for a picture that is nearly black or nearly one tone, or cannot be looked at now."""
    try:
        grey = media.open_image(path).convert("L")  # checks that the file may be read
    except Exception:  # gone, locked, online only or damaged since the scan
        return False
    grey.thumbnail((_SIDE, _SIDE))
    darkest, lightest = np.percentile(np.asarray(grey), (1, 99))
    return bool(lightest >= _BLACK and lightest - darkest >= _ONE_TONE)


def blurry(records: list[dict], labels: dict, exclude: set[int]) -> set[int]:
    """The ids of the blurry photos. Put the kept shots of similar groups in exclude.

    The folders of dupes.NO_SIMILAR, PNGs, videos and records without a picture are never blurry.
    """
    return {record["id"] for record in records
            if dupes.comparable(record, exclude) and dupes.labelled_as_picture(record, labels)
            and 0 < record["sharpness"] < BLUR_THRESHOLD and _can_judge(record["path"])}
