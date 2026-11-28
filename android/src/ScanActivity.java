package nz.indoorraceway.control;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.hardware.Camera;
import android.os.Bundle;
import android.view.Gravity;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.widget.FrameLayout;
import android.widget.TextView;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.ReaderException;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

@SuppressWarnings("deprecation")
public final class ScanActivity extends Activity implements SurfaceHolder.Callback {
    private final ExecutorService decoder = Executors.newSingleThreadExecutor();
    private Camera camera;
    private SurfaceHolder surface;
    private boolean active;
    private TextView prompt;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        FrameLayout layout = new FrameLayout(this);
        layout.setBackgroundColor(Color.BLACK);
        SurfaceView preview = new SurfaceView(this);
        preview.getHolder().addCallback(this);
        layout.addView(preview, new FrameLayout.LayoutParams(-1, -1));
        prompt = new TextView(this);
        String message = getIntent().getStringExtra("prompt");
        prompt.setText(message == null ? "Point the camera at the Indoor Raceway pairing QR" : message);
        prompt.setTextColor(Color.WHITE);
        prompt.setTextSize(17);
        prompt.setGravity(Gravity.CENTER);
        prompt.setPadding(20, 20, 20, 20);
        prompt.setBackgroundColor(0xdd121922);
        layout.addView(prompt, new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM));
        setContentView(layout);
    }

    @Override public void surfaceCreated(SurfaceHolder holder) {
        surface = holder;
        openCamera();
    }

    @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {}

    @Override public void surfaceDestroyed(SurfaceHolder holder) {
        surface = null;
        releaseCamera();
    }

    @Override protected void onResume() {
        super.onResume();
        active = true;
        openCamera();
    }

    @Override protected void onPause() {
        active = false;
        releaseCamera();
        super.onPause();
    }

    @Override protected void onDestroy() {
        decoder.shutdownNow();
        super.onDestroy();
    }

    private void openCamera() {
        if (!active || surface == null || camera != null) return;
        try {
            camera = Camera.open();
            Camera.Parameters parameters = camera.getParameters();
            if (parameters.getSupportedFocusModes().contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                parameters.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
                camera.setParameters(parameters);
            }
            camera.setDisplayOrientation(90);
            camera.setPreviewDisplay(surface);
            camera.startPreview();
            camera.setOneShotPreviewCallback(this::decodeFrame);
        } catch (IOException | RuntimeException unavailable) {
            releaseCamera();
            prompt.setText("Camera unavailable. Go back and try again.");
        }
    }

    private void releaseCamera() {
        if (camera == null) return;
        camera.setOneShotPreviewCallback(null);
        camera.release();
        camera = null;
    }

    private void decodeFrame(byte[] frame, Camera sourceCamera) {
        if (camera != sourceCamera || frame == null) return;
        Camera.Size size = sourceCamera.getParameters().getPreviewSize();
        decoder.execute(() -> {
            String text = null;
            try {
                PlanarYUVLuminanceSource source = new PlanarYUVLuminanceSource(
                    frame, size.width, size.height, 0, 0, size.width, size.height, false
                );
                text = new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(source))).getText();
            } catch (ReaderException ignored) {}
            String code = text;
            runOnUiThread(() -> {
                if (camera != sourceCamera) return;
                String expected = getIntent().getStringExtra("pattern");
                if (code != null && (expected == null ? code.startsWith("porirua://") : code.matches(expected))) {
                    setResult(RESULT_OK, new Intent().putExtra("pairing", code));
                    finish();
                } else {
                    sourceCamera.setOneShotPreviewCallback(this::decodeFrame);
                }
            });
        });
    }
}
