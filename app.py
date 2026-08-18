from flask import Flask, request, jsonify, render_template_string, send_file
import replicate
import os
import uuid
import json
import time
import threading
from werkzeug.utils import secure_filename
from PIL import Image, ImageDraw, ImageFont
import requests
from io import BytesIO

app = Flask(__name__)

# ========== 配置区（部署前必须修改） ==========
REPLICATE_API_TOKEN = os.environ.get("REPLICATE_API_TOKEN")
# Gumroad产品Permalink（产品链接最后那段，如 "pet-portrait-hd"）
GUMROAD_PRODUCT_ID = os.environ.get("GUMROAD_PRODUCT_ID", "your-product-permalink")
# 可选：Gumroad Access Token（用于高级验证，基础验证不需要）
GUMROAD_ACCESS_TOKEN = os.environ.get("GUMROAD_ACCESS_TOKEN", "")
# AI模型ID —— 去 https://replicate.com/explore 搜 "image to image" 找合适的
MODEL_ID = os.environ.get("REPLICATE_MODEL", "runwayml/stable-diffusion-v1-5")

# 图片保存目录
UPLOAD_FOLDER = "/tmp/pet_portraits"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# 已使用的License Key记录文件
USED_KEYS_FILE = os.path.join(UPLOAD_FOLDER, "used_keys.json")

STYLE_PROMPTS = {
    "oil": "oil painting portrait of a pet, classical art style, canvas texture, masterpiece, highly detailed, artistic, Rembrandt lighting, 8k",
    "watercolor": "watercolor painting of a pet, soft colors, flowing pigments, artistic, delicate, on textured paper, beautiful, 8k",
    "cartoon": "cute cartoon portrait of a pet, vibrant colors, clean lines, Disney Pixar inspired, adorable, high quality, 8k",
    "pixel": "pixel art portrait of a pet, retro 16-bit style, colorful, crisp pixels, nostalgic video game aesthetic, 8k"
}

# ========== 工具函数 ==========

def load_used_keys():
    if os.path.exists(USED_KEYS_FILE):
        with open(USED_KEYS_FILE, "r") as f:
            return json.load(f)
    return {}

def save_used_keys(data):
    with open(USED_KEYS_FILE, "w") as f:
        json.dump(data, f)

def add_watermark(image_path, output_path):
    try:
        img = Image.open(image_path).convert("RGBA")
        img.thumbnail((800, 800), Image.LANCZOS)
        watermark = Image.new("RGBA", img.size, (255, 255, 255, 0))
        draw = ImageDraw.Draw(watermark)
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 60)
        except:
            font = ImageFont.load_default()
        text = "PREVIEW"
        bbox = draw.textbbox((0, 0), text, font=font)
        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]
        position = ((img.width - text_width) // 2, (img.height - text_height) // 2)
        draw.text(position, text, font=font, fill=(255, 255, 255, 128))
        result = Image.alpha_composite(img, watermark)
        result = result.convert("RGB")
        result.save(output_path, "JPEG", quality=60)
        return True
    except Exception as e:
        print(f"Watermark error: {e}")
        Image.open(image_path).convert("RGB").save(output_path, "JPEG", quality=60)
        return True

def verify_gumroad_license(license_key):
    if not license_key or len(license_key) < 4:
        return False, "Please enter a valid license key", None
    used_keys = load_used_keys()
    if license_key in used_keys:
        return False, "This license key has already been used. Each key can only unlock one portrait.", None
    try:
        resp = requests.post(
            "https://api.gumroad.com/v2/licenses/verify",
            data={"product_id": GUMROAD_PRODUCT_ID, "license_key": license_key},
            timeout=10
        )
        data = resp.json()
        if not data.get("success"):
            error_msg = data.get("message", "Invalid license key")
            return False, f"License verification failed: {error_msg}", None
        uses = data.get("uses", 0)
        if uses >= 1:
            used_keys[license_key] = {"used_at": time.time(), "uses": uses}
            save_used_keys(used_keys)
            return False, "This license key has already been used.", None
        purchase_email = None
        if data.get("purchase"):
            purchase_email = data["purchase"].get("email")
        return True, "Valid", purchase_email
    except requests.exceptions.RequestException as e:
        return False, f"Network error verifying license. Please try again. ({str(e)})", None
    except Exception as e:
        return False, f"Verification error: {str(e)}", None

def cleanup_old_files():
    now = time.time()
    cutoff = now - 7 * 24 * 3600
    for filename in os.listdir(UPLOAD_FOLDER):
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        if os.path.isfile(filepath) and os.path.getmtime(filepath) < cutoff:
            try:
                os.remove(filepath)
            except:
                pass

cleanup_old_files()

def schedule_cleanup():
    while True:
        time.sleep(24 * 3600)
        cleanup_old_files()

threading.Thread(target=schedule_cleanup, daemon=True).start()

# ========== 前端HTML（含localStorage恢复逻辑） ==========
HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>PetPortrait AI</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap" rel="stylesheet">
    <style>body{font-family:'Inter',sans-serif;}</style>
</head>
<body class="bg-gradient-to-br from-orange-50 to-pink-50 min-h-screen">
    <div class="max-w-2xl mx-auto px-4 py-10">
        <!-- Header -->
        <div class="text-center mb-8">
            <div class="text-5xl mb-3">🐾</div>
            <h1 class="text-4xl font-bold text-gray-900 mb-2">PetPortrait AI</h1>
            <p class="text-lg text-gray-600">Turn your pet photo into a masterpiece</p>
        </div>

        <!-- Step 1: Upload -->
        <div id="step-upload" class="bg-white rounded-2xl shadow-lg p-6 mb-4">
            <div class="flex items-center gap-2 mb-4">
                <span class="bg-orange-500 text-white text-xs font-bold px-2 py-1 rounded">STEP 1</span>
                <h3 class="font-semibold text-gray-800">Upload Your Pet Photo</h3>
            </div>
            <div id="dropZone" class="border-2 border-dashed border-gray-300 rounded-xl p-8 text-center cursor-pointer hover:border-orange-400 hover:bg-orange-50 transition">
                <input type="file" id="fileInput" accept="image/*" class="hidden">
                <div id="uploadPrompt">
                    <div class="text-4xl mb-2">📸</div>
                    <p class="text-gray-600 font-medium">Click or drag to upload</p>
                    <p class="text-sm text-gray-400 mt-1">JPG, PNG up to 5MB</p>
                </div>
                <img id="preview" class="hidden max-h-56 mx-auto rounded-lg shadow-sm">
            </div>
        </div>

        <!-- Step 2: Style -->
        <div id="step-style" class="bg-white rounded-2xl shadow-lg p-6 mb-4 opacity-50 pointer-events-none">
            <div class="flex items-center gap-2 mb-4">
                <span class="bg-orange-500 text-white text-xs font-bold px-2 py-1 rounded">STEP 2</span>
                <h3 class="font-semibold text-gray-800">Choose Art Style</h3>
            </div>
            <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
                <button onclick="selectStyle('oil')" id="btn-oil" class="style-btn p-3 rounded-xl border-2 border-orange-500 bg-orange-50 text-center transition hover:shadow-md">
                    <div class="text-2xl mb-1">🎨</div>
                    <div class="font-medium text-sm">Oil Painting</div>
                </button>
                <button onclick="selectStyle('watercolor')" id="btn-watercolor" class="style-btn p-3 rounded-xl border-2 border-gray-200 hover:border-orange-300 text-center transition hover:shadow-md">
                    <div class="text-2xl mb-1">💧</div>
                    <div class="font-medium text-sm">Watercolor</div>
                </button>
                <button onclick="selectStyle('cartoon')" id="btn-cartoon" class="style-btn p-3 rounded-xl border-2 border-gray-200 hover:border-orange-300 text-center transition hover:shadow-md">
                    <div class="text-2xl mb-1">✨</div>
                    <div class="font-medium text-sm">Cartoon</div>
                </button>
                <button onclick="selectStyle('pixel')" id="btn-pixel" class="style-btn p-3 rounded-xl border-2 border-gray-200 hover:border-orange-300 text-center transition hover:shadow-md">
                    <div class="text-2xl mb-1">👾</div>
                    <div class="font-medium text-sm">Pixel Art</div>
                </button>
            </div>
            <button onclick="generatePreview()" id="generateBtn" class="w-full mt-4 bg-gray-900 text-white font-semibold py-3 rounded-xl hover:bg-gray-800 transition disabled:opacity-50">
                ✨ Generate Free Preview
            </button>
        </div>

        <!-- Step 3: Preview -->
        <div id="step-preview" class="hidden bg-white rounded-2xl shadow-lg p-6 mb-4">
            <div class="flex items-center gap-2 mb-4">
                <span class="bg-green-500 text-white text-xs font-bold px-2 py-1 rounded">STEP 3</span>
                <h3 class="font-semibold text-gray-800">Your Preview</h3>
            </div>
            <div class="grid md:grid-cols-2 gap-4 mb-4">
                <div>
                    <p class="text-xs text-gray-500 mb-1 font-medium uppercase tracking-wide">Original</p>
                    <img id="originalImg" class="w-full rounded-lg border bg-gray-100">
                </div>
                <div class="relative">
                    <p class="text-xs text-gray-500 mb-1 font-medium uppercase tracking-wide">Preview</p>
                    <img id="previewResult" class="w-full rounded-lg border bg-gray-100">
                    <div class="absolute inset-0 flex items-center justify-center pointer-events-none">
                        <span class="bg-black/60 text-white text-xs px-2 py-1 rounded font-bold rotate-[-15deg]">PREVIEW</span>
                    </div>
                </div>
            </div>
            <div class="bg-orange-50 border border-orange-200 rounded-xl p-4 text-center">
                <p class="text-gray-800 font-semibold mb-1">Love it? Unlock the HD version!</p>
                <p class="text-sm text-gray-600 mb-3">High-resolution, watermark-free download</p>
                <a id="buyLink" href="#" target="_blank" class="inline-block bg-orange-500 text-white font-bold px-8 py-3 rounded-xl hover:bg-orange-600 transition shadow-lg text-lg">
                    🔓 Unlock HD — $4.99
                </a>
                <p class="text-xs text-gray-400 mt-2">You will receive a License Key instantly after payment</p>
            </div>
        </div>

        <!-- Step 4: Unlock -->
        <div id="step-unlock" class="hidden bg-white rounded-2xl shadow-lg p-6 mb-4">
            <div class="flex items-center gap-2 mb-4">
                <span class="bg-purple-500 text-white text-xs font-bold px-2 py-1 rounded">STEP 4</span>
                <h3 class="font-semibold text-gray-800">Enter Your License Key</h3>
            </div>
            <p class="text-sm text-gray-600 mb-3">After payment, copy your License Key from Gumroad and paste it here:</p>
            <div class="flex gap-2">
                <input type="text" id="licenseInput" placeholder="XXXX-XXXX-XXXX" class="flex-1 border-2 border-gray-200 rounded-xl px-4 py-3 font-mono text-lg focus:border-orange-500 focus:outline-none uppercase">
                <button onclick="verifyLicense()" id="verifyBtn" class="bg-gray-900 text-white font-semibold px-6 py-3 rounded-xl hover:bg-gray-800 transition">
                    Unlock
                </button>
            </div>
            <p class="text-xs text-gray-400 mt-2">Each key unlocks one portrait and can only be used once.</p>
        </div>

        <!-- Step 5: Download -->
        <div id="step-download" class="hidden bg-white rounded-2xl shadow-lg p-6 mb-4 text-center">
            <div class="text-5xl mb-3">🎉</div>
            <h3 class="font-bold text-xl text-gray-900 mb-2">Your HD Portrait is Ready!</h3>
            <p class="text-gray-600 mb-4">High-resolution, watermark-free. Click below to download.</p>
            <img id="hdPreview" class="w-full max-w-sm mx-auto rounded-lg shadow-md mb-4 border">
            <a id="downloadBtn" href="#" class="inline-block bg-green-500 text-white font-bold px-8 py-3 rounded-xl hover:bg-green-600 transition shadow-lg text-lg">
                ⬇️ Download HD Image
            </a>
            <p class="text-xs text-gray-400 mt-3">The download link is valid for 7 days</p>
        </div>

        <!-- Loading -->
        <div id="loading" class="hidden text-center py-8">
            <div class="inline-block animate-spin rounded-full h-10 w-10 border-b-2 border-orange-500 mb-3"></div>
            <p class="text-gray-600 font-medium" id="loadingText">Creating your masterpiece...</p>
        </div>

        <!-- Error -->
        <div id="error" class="hidden mt-4 p-4 bg-red-50 text-red-700 rounded-xl text-center font-medium"></div>

        <!-- Footer -->
        <div class="text-center mt-10 text-gray-400 text-sm">
            <p>Made with ❤️ for pet lovers · <a href="mailto:hello@petportrait.ai" class="underline hover:text-gray-600">Contact Support</a></p>
        </div>
    </div>

    <script>
        let selectedStyle = 'oil';
        let currentJobId = null;
        let gumroadProductUrl = "https://gumroad.com/l/" + "YOUR_GUMROAD_PRODUCT_PERMALINK"; // 改成你的，如 "pet-portrait-hd"

        // ========== 页面加载时：尝试恢复进度 ==========
        window.onload = function() {
            const urlParams = new URLSearchParams(window.location.search);
            const savedJobId = urlParams.get('job') || localStorage.getItem('petportrait_job_id');
            if (savedJobId) {
                restoreProgress(savedJobId);
            }
        };

        async function restoreProgress(jobId) {
            try {
                const res = await fetch('/check-job/' + jobId);
                const data = await res.json();
                if (!data.exists) {
                    localStorage.removeItem('petportrait_job_id');
                    localStorage.removeItem('petportrait_unlocked_' + jobId);
                    history.replaceState(null, '', window.location.pathname);
                    return;
                }
                currentJobId = jobId;
                document.getElementById('originalImg').src = data.preview_url;
                document.getElementById('previewResult').src = data.preview_url;
                document.getElementById('step-preview').classList.remove('hidden');
                document.getElementById('step-unlock').classList.remove('hidden');
                const buyUrl = gumroadProductUrl + '?wanted=true&job_id=' + jobId;
                document.getElementById('buyLink').href = buyUrl;
                const unlockedKey = localStorage.getItem('petportrait_unlocked_' + jobId);
                if (unlockedKey) {
                    showDownload(unlockedKey);
                }
            } catch (e) {
                console.log('Restore failed', e);
            }
        }

        // ========== 上传 ==========
        const dropZone = document.getElementById('dropZone');
        const fileInput = document.getElementById('fileInput');
        dropZone.onclick = () => fileInput.click();
        fileInput.onchange = (e) => handleFile(e.target.files[0]);
        dropZone.ondragover = (e) => { e.preventDefault(); dropZone.classList.add('border-orange-400', 'bg-orange-50'); };
        dropZone.ondragleave = () => { dropZone.classList.remove('border-orange-400', 'bg-orange-50'); };
        dropZone.ondrop = (e) => { e.preventDefault(); dropZone.classList.remove('border-orange-400', 'bg-orange-50'); handleFile(e.dataTransfer.files[0]); };

        function handleFile(file) {
            if (!file || !file.type.startsWith('image/')) { showError('Please upload a valid image (JPG or PNG)'); return; }
            if (file.size > 5 * 1024 * 1024) { showError('Image too large. Max 5MB.'); return; }
            if (currentJobId) {
                localStorage.removeItem('petportrait_job_id');
                localStorage.removeItem('petportrait_unlocked_' + currentJobId);
                history.replaceState(null, '', window.location.pathname);
            }
            const reader = new FileReader();
            reader.onload = (e) => {
                document.getElementById('preview').src = e.target.result;
                document.getElementById('preview').classList.remove('hidden');
                document.getElementById('uploadPrompt').classList.add('hidden');
                document.getElementById('step-style').classList.remove('opacity-50', 'pointer-events-none');
            };
            reader.readAsDataURL(file);
            window.uploadedFile = file;
        }

        function selectStyle(style) {
            selectedStyle = style;
            document.querySelectorAll('.style-btn').forEach(btn => {
                btn.classList.remove('border-orange-500', 'bg-orange-50');
                btn.classList.add('border-gray-200');
            });
            document.getElementById('btn-' + style).classList.remove('border-gray-200');
            document.getElementById('btn-' + style).classList.add('border-orange-500', 'bg-orange-50');
        }

        async function generatePreview() {
            if (!window.uploadedFile) { showError('Please upload a photo first'); return; }
            const btn = document.getElementById('generateBtn');
            const loading = document.getElementById('loading');
            btn.disabled = true; btn.textContent = 'Generating...';
            loading.classList.remove('hidden');
            hideError();

            const formData = new FormData();
            formData.append('image', window.uploadedFile);
            formData.append('style', selectedStyle);

            try {
                const res = await fetch('/generate-preview', { method: 'POST', body: formData });
                const data = await res.json();
                if (data.error) throw new Error(data.error);
                currentJobId = data.job_id;
                localStorage.setItem('petportrait_job_id', currentJobId);
                history.pushState(null, '', '?job=' + currentJobId);
                document.getElementById('originalImg').src = URL.createObjectURL(window.uploadedFile);
                document.getElementById('previewResult').src = data.preview_url;
                const buyUrl = gumroadProductUrl + '?wanted=true&job_id=' + currentJobId;
                document.getElementById('buyLink').href = buyUrl;
                document.getElementById('step-preview').classList.remove('hidden');
                document.getElementById('step-unlock').classList.remove('hidden');
                document.getElementById('step-unlock').scrollIntoView({ behavior: 'smooth' });
            } catch (err) {
                showError(err.message || 'Generation failed. Try a different photo or style.');
            } finally {
                loading.classList.add('hidden');
                btn.disabled = false; btn.textContent = '✨ Generate Free Preview';
            }
        }

        async function verifyLicense() {
            const key = document.getElementById('licenseInput').value.trim();
            if (!key) { showError('Please enter your license key'); return; }
            if (!currentJobId) { showError('Session expired. Please re-upload your photo.'); return; }
            const btn = document.getElementById('verifyBtn');
            btn.disabled = true; btn.textContent = 'Verifying...';
            hideError();
            try {
                const res = await fetch('/verify-license', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ license_key: key, job_id: currentJobId })
                });
                const data = await res.json();
                if (!data.success) throw new Error(data.error || 'Verification failed');
                localStorage.setItem('petportrait_unlocked_' + currentJobId, key);
                showDownload(key);
            } catch (err) {
                showError(err.message);
            } finally {
                btn.disabled = false; btn.textContent = 'Unlock';
            }
        }

        function showDownload(licenseKey) {
            fetch('/download/' + currentJobId + '?type=hd&key=' + licenseKey)
                .then(res => {
                    if (!res.ok) throw new Error('Download unavailable');
                    return res.blob();
                })
                .then(blob => {
                    const url = URL.createObjectURL(blob);
                    document.getElementById('hdPreview').src = url;
                    document.getElementById('downloadBtn').href = url;
                    document.getElementById('downloadBtn').download = 'pet-portrait-' + currentJobId + '.jpg';
                    document.getElementById('step-download').classList.remove('hidden');
                    document.getElementById('step-download').scrollIntoView({ behavior: 'smooth' });
                })
                .catch(err => {
                    showError('Could not load HD image. It may have expired.');
                });
        }

        function showError(msg) {
            const el = document.getElementById('error');
            el.textContent = msg; el.classList.remove('hidden');
            setTimeout(() => el.classList.add('hidden'), 6000);
        }
        function hideError() { document.getElementById('error').classList.add('hidden'); }
    </script>
</body>
</html>
"""

# ========== API路由 ==========

@app.route("/")
def index():
    return render_template_string(HTML)

@app.route("/check-job/<job_id>")
def check_job(job_id):
    preview_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_preview.jpg")
    exists = os.path.exists(preview_path)
    return jsonify({
        "exists": exists,
        "has_hd": os.path.exists(os.path.join(UPLOAD_FOLDER, f"{job_id}_hd.jpg")),
        "preview_url": f"/download/{job_id}?type=preview" if exists else None
    })

@app.route("/generate-preview", methods=["POST"])
def generate_preview():
    if "image" not in request.files:
        return jsonify({"error": "No image uploaded"}), 400
    file = request.files["image"]
    style = request.form.get("style", "oil")
    if not REPLICATE_API_TOKEN:
        return jsonify({"error": "Server not configured: REPLICATE_API_TOKEN missing"}), 500
    job_id = str(uuid.uuid4())[:10]
    temp_path = None
    try:
        filename = secure_filename(file.filename)
        temp_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_upload_{filename}")
        file.save(temp_path)
        client = replicate.Client(api_token=REPLICATE_API_TOKEN)
        with open(temp_path, "rb") as f:
            replicate_file = client.files.create(file=f)
            image_url = replicate_file.urls["get"]
        prompt = STYLE_PROMPTS.get(style, STYLE_PROMPTS["oil"])
        output = client.run(
            MODEL_ID,
            input={
                "prompt": prompt,
                "image": image_url,
                "strength": 0.75,
                "num_inference_steps": 25,
                "guidance_scale": 7.5,
            }
        )
        result_url = output[0] if isinstance(output, list) else output
        hd_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_hd.jpg")
        r = requests.get(result_url, timeout=60)
        r.raise_for_status()
        with open(hd_path, "wb") as f:
            f.write(r.content)
        preview_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_preview.jpg")
        add_watermark(hd_path, preview_path)
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
        return jsonify({
            "job_id": job_id,
            "preview_url": f"/download/{job_id}?type=preview"
        })
    except Exception as e:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
        for suffix in ["_hd.jpg", "_preview.jpg"]:
            p = os.path.join(UPLOAD_FOLDER, f"{job_id}{suffix}")
            if os.path.exists(p):
                os.remove(p)
        return jsonify({"error": f"Generation failed: {str(e)}. Try a different photo or check your Replicate model settings."}), 500

@app.route("/verify-license", methods=["POST"])
def verify_license():
    data = request.get_json()
    if not data:
        return jsonify({"success": False, "error": "Invalid request"}), 400
    license_key = data.get("license_key", "").strip().upper()
    job_id = data.get("job_id", "").strip()
    if not license_key:
        return jsonify({"success": False, "error": "Please enter your license key"}), 400
    if not job_id:
        return jsonify({"success": False, "error": "Session expired. Please re-upload your photo."}), 400
    hd_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_hd.jpg")
    if not os.path.exists(hd_path):
        return jsonify({"success": False, "error": "Your portrait has expired (images are kept for 7 days). Please re-upload and generate a new preview."}), 400
    is_valid, message, email = verify_gumroad_license(license_key)
    if not is_valid:
        return jsonify({"success": False, "error": message}), 400
    used_keys = load_used_keys()
    used_keys[license_key] = {"used_at": time.time(), "job_id": job_id, "email": email}
    save_used_keys(used_keys)
    return jsonify({
        "success": True,
        "download_url": f"/download/{job_id}?type=hd&key={license_key}"
    })

@app.route("/download/<job_id>")
def download_file(job_id):
    file_type = request.args.get("type", "preview")
    if file_type == "preview":
        filepath = os.path.join(UPLOAD_FOLDER, f"{job_id}_preview.jpg")
        if not os.path.exists(filepath):
            return "Preview not found. It may have expired.", 404
        return send_file(filepath, mimetype="image/jpeg")
    elif file_type == "hd":
        license_key = request.args.get("key", "").strip().upper()
        used_keys = load_used_keys()
        key_record = used_keys.get(license_key)
        if not key_record or key_record.get("job_id") != job_id:
            return "Unauthorized. Please verify your license key first.", 403
        filepath = os.path.join(UPLOAD_FOLDER, f"{job_id}_hd.jpg")
        if not os.path.exists(filepath):
            return "HD image not found. It may have expired (images are kept for 7 days).", 404
        return send_file(filepath, mimetype="image/jpeg", as_attachment=True, download_name=f"pet-portrait-{job_id}.jpg")
    else:
        return "Invalid type", 400

@app.route("/health")
def health():
    return jsonify({"status": "ok", "version": "1.1.0"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
