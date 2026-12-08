import easyocr
import numpy as np
from PIL import Image
from presidio_image_redactor import OCR, ImageAnalyzerEngine, ImageRedactorEngine

class EasyOCREngine(OCR):
    def __init__(self, languages=["en"], gpu=False):
        self.reader = easyocr.Reader(languages, gpu=gpu)

    def perform_ocr(self, image: object, **kwargs) -> dict:
        # Convert PIL Image to NumPy array for EasyOCR
        if isinstance(image, Image.Image):
            img_np = np.array(image)
        else:
            img_np = image

        results = self.reader.readtext(img_np)

        # Format output to match Presidio's expected Tesseract-style dict
        ocr_dict = {
            "left": [],
            "top": [],
            "width": [],
            "height": [],
            "text": [],
            "conf": []
        }

        for bbox, text, conf in results:
            # bbox is [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
            x_coords = [point[0] for point in bbox]
            y_coords = [point[1] for point in bbox]
            
            left = int(min(x_coords))
            top = int(min(y_coords))
            width = int(max(x_coords) - left)
            height = int(max(y_coords) - top)

            ocr_dict["left"].append(left)
            ocr_dict["top"].append(top)
            ocr_dict["width"].append(width)
            ocr_dict["height"].append(height)
            ocr_dict["text"].append(text)
            ocr_dict["conf"].append(int(conf * 100))

        return ocr_dict