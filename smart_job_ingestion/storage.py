"""Static files storage used in production.

WhiteNoise hashes filenames so browsers can cache them forever. The default
manifest storage raises if a referenced file is not in the manifest, which means
templates cannot render until `collectstatic` has run - that breaks the test
suite and a fresh checkout for no real benefit.

`manifest_strict = False` falls back to the plain filename instead of raising.
Production still gets hashed URLs, because the build step runs collectstatic.
"""

from whitenoise.storage import CompressedManifestStaticFilesStorage


class ForgivingManifestStaticFilesStorage(CompressedManifestStaticFilesStorage):
    manifest_strict = False
