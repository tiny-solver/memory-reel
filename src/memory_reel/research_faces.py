"""Opt-in SCRFD + ArcFace adapter for locally supplied research weights."""

from importlib.util import find_spec

from PIL import Image

from .people import dependencies


def model_paths(folder):
    if not find_spec("insightface") or not find_spec("onnxruntime"):
        raise ValueError("SCRFD + ArcFace requires the optional 'research' dependencies.")
    paths = (folder / "det_10g.onnx", folder / "w600k_r50.onnx")
    if not all(path.is_file() for path in paths):
        raise ValueError("Choose the existing buffalo_l folder with both ONNX files.")
    return paths


class BuffaloEngine:
    def __init__(self, folder):
        from insightface.app.common import Face
        from insightface.model_zoo import get_model
        from onnxruntime import SessionOptions

        self.cv, self.np = dependencies()
        detector, recognizer = model_paths(folder)
        options = SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        runtime = {"providers": ["CPUExecutionProvider"], "sess_options": options}
        self.detector = get_model(str(detector), **runtime)
        self.recognizer = get_model(str(recognizer), **runtime)
        if not self.detector or not self.recognizer:
            raise ValueError("The research weights could not be loaded.")
        self.detector.prepare(ctx_id=-1, input_size=(1280, 1280), det_thresh=.5)
        self.recognizer.prepare(ctx_id=-1)
        self.face = Face

    def features(self, image, maximum=1280):
        image.thumbnail((maximum, maximum), Image.Resampling.BILINEAR)
        width, height = image.size
        cv, np = self.cv, self.np
        pixels = cv.cvtColor(np.asarray(image.convert("RGB")), cv.COLOR_RGB2BGR)
        boxes, points = self.detector.detect(pixels)
        faces = []
        for i, (x1, y1, x2, y2, score) in enumerate(boxes):
            face = self.face(bbox=boxes[i, :4], kps=points[i], det_score=score)
            self.recognizer.get(pixels, face)
            vector = face.normed_embedding
            if vector is not None and np.all(np.isfinite(vector)):
                box = (float(x1 / width), float(y1 / height), float((x2-x1) / width), float((y2-y1) / height))
                faces.append((box, vector.astype("<f4")))
        return sorted(faces, key=lambda face: face[0][:2])
