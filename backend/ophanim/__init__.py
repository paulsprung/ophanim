import os

# Obergrenze für das Auspacken fremder Bilder, muss vor dem ersten Import von cv2 gesetzt sein.
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", "50000000")

__version__ = "1.1.0"
