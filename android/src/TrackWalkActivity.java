package nz.indoorraceway.control;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.PackageManager;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Bundle;
import android.os.Build;
import android.os.SystemClock;
import android.view.Surface;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.UUID;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public final class TrackWalkActivity extends Activity implements LocationListener, SensorEventListener {
    private static final int INDOOR = 101, GPS = 102, LOCATION = 103, MAX_SAMPLES = 1800;
    private static final Locale NZ = Locale.forLanguageTag("en-NZ");
    private final float[] rotation = new float[9];
    private final float[] screenRotation = new float[9];
    private JSONArray samples = new JSONArray();
    private boolean walking, indoor, uploading, headingReady, stepHigh;
    private double heading, x, y, gravity, stepLength, walked;
    private long lastStep;
    private Location origin, previous;
    private String capture;
    private SensorManager sensors;
    private LocationManager locations;
    private RadioGroup modes;
    private EditText stride;
    private TextView status;
    private Button start, finish, coil, pit, send;
    private WalkPreview preview;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        sensors = getSystemService(SensorManager.class);
        locations = getSystemService(LocationManager.class);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(dp(16), dp(8), dp(16), dp(8));
        setContentView(page);
        TextView title = label("Walk the track", 23);
        page.addView(title);
        page.addView(label("Use an empty track. Start at the timing coil, walk the centreline in race direction, then finish at the same coil.", 15));
        modes = new RadioGroup(this);
        modes.setOrientation(RadioGroup.HORIZONTAL);
        mode("Indoor steps", INDOOR);
        mode("GPS", GPS);
        modes.check(INDOOR);
        page.addView(modes);
        LinearLayout calibration = new LinearLayout(this);
        calibration.addView(label("Metres per step", 15), new LinearLayout.LayoutParams(0, -2, 1));
        stride = new EditText(this);
        stride.setSingleLine(true);
        stride.setInputType(8194);
        stride.setText("0.70");
        calibration.addView(stride, new LinearLayout.LayoutParams(dp(100), dp(44)));
        page.addView(calibration);
        modes.setOnCheckedChangeListener((group, id) -> calibration.setVisibility(id == INDOOR ? View.VISIBLE : View.GONE));
        status = label("For indoor steps, hold the tablet flat with its top edge pointing where you walk.", 15);
        status.setMinLines(2);
        page.addView(status);
        preview = new WalkPreview();
        page.addView(preview, new LinearLayout.LayoutParams(-1, 0, 1));
        LinearLayout actions = new LinearLayout(this);
        page.addView(actions);
        start = action(actions, "Start at coil", this::askStart);
        finish = action(actions, "Finish walk", this::finishWalk);
        LinearLayout markers = new LinearLayout(this);
        page.addView(markers);
        coil = action(markers, "Mark coil", () -> mark("coil"));
        pit = action(markers, "Mark pit", () -> mark("pit"));
        send = new Button(this);
        send.setText("Send draft to timing PC");
        send.setOnClickListener(view -> upload());
        page.addView(send, new LinearLayout.LayoutParams(-1, dp(52)));
        try {
            JSONObject draft = new JSONObject(getPreferences(MODE_PRIVATE).getString("draft", ""));
            capture = draft.getString("capture");
            indoor = "indoor".equals(draft.getString("method"));
            samples = draft.getJSONArray("samples");
            status.setText("Saved walk ready to send.");
        } catch (JSONException ignored) { }
        refresh();
    }

    private int dp(int value) { return Math.round(value * getResources().getDisplayMetrics().density); }

    private TextView label(String text, int size) {
        TextView label = new TextView(this);
        label.setText(text);
        label.setTextSize(size);
        return label;
    }

    private void mode(String title, int id) {
        RadioButton button = new RadioButton(this);
        button.setId(id);
        button.setText(title);
        modes.addView(button);
    }

    private Button action(LinearLayout row, String title, Runnable callback) {
        Button button = new Button(this);
        button.setText(title);
        button.setOnClickListener(view -> callback.run());
        row.addView(button, new LinearLayout.LayoutParams(0, dp(52), 1));
        return button;
    }

    private void refresh() {
        start.setEnabled(!walking && !uploading);
        finish.setEnabled(walking && samples.length() >= 8);
        coil.setEnabled(walking && samples.length() > 1);
        pit.setEnabled(coil.isEnabled());
        send.setEnabled(!walking && !uploading && samples.length() >= 8);
        stride.setEnabled(!walking);
        for (int i = 0; i < modes.getChildCount(); i++) modes.getChildAt(i).setEnabled(!walking);
        preview.invalidate();
    }

    private void askStart() {
        if (samples.length() >= 8) {
            new AlertDialog.Builder(this).setMessage("Replace the walk saved on this device?")
                .setNegativeButton("Cancel", null).setPositiveButton("Start walk", (dialog, which) -> begin()).show();
        } else begin();
    }

    @SuppressWarnings("MissingPermission")
    private void begin() {
        boolean useIndoor = modes.getCheckedRadioButtonId() == INDOOR;
        if (useIndoor) {
            try {
                stepLength = Double.parseDouble(stride.getText().toString().replace(',', '.'));
                if (!(stepLength >= 0.25 && stepLength <= 1.4)) throw new NumberFormatException();
            } catch (NumberFormatException invalid) {
                status.setText("Enter a measured step length from 0.25 to 1.40 m.");
                return;
            }
            Sensor turn = sensors == null ? null : sensors.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR);
            if (turn == null && sensors != null) turn = sensors.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR);
            Sensor step = sensors != null && Build.VERSION.SDK_INT < 29 ? sensors.getDefaultSensor(Sensor.TYPE_STEP_DETECTOR) : null;
            if (step == null && sensors != null) step = sensors.getDefaultSensor(Sensor.TYPE_ACCELEROMETER);
            if (turn == null || step == null || !sensors.registerListener(this, turn, SensorManager.SENSOR_DELAY_GAME)
                    || !sensors.registerListener(this, step, SensorManager.SENSOR_DELAY_GAME)) {
                if (sensors != null) sensors.unregisterListener(this);
                status.setText("Indoor walking needs an accelerometer and a rotation sensor. Try another staff device.");
                return;
            }
        } else {
            if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[] {Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION}, LOCATION);
                return;
            }
            if (locations == null || !locations.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                status.setText("Turn on GPS in the device’s location settings.");
                return;
            }
            try {
                locations.requestLocationUpdates(LocationManager.GPS_PROVIDER, 500, 0, this);
            } catch (IllegalArgumentException | SecurityException unavailable) {
                status.setText("GPS is unavailable on this device.");
                return;
            }
        }
        indoor = useIndoor;
        walking = true;
        capture = UUID.randomUUID().toString();
        samples = new JSONArray();
        origin = previous = null;
        walked = x = y = gravity = 0;
        headingReady = stepHigh = false;
        lastStep = 0;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        status.setText(indoor ? "Hold flat and wait for the heading before walking." : "Wait at the coil for a GPS fix within 8 m.");
        refresh();
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code == LOCATION && checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) begin();
        else if (code == LOCATION) status.setText("GPS mode needs precise location permission. Indoor steps are available without it.");
    }

    @Override public void onLocationChanged(Location fix) {
        if (!walking || indoor || !fix.hasAccuracy() || fix.getAccuracy() > 8
                || SystemClock.elapsedRealtimeNanos() - fix.getElapsedRealtimeNanos() > 3_000_000_000L) return;
        if (origin == null) {
            origin = previous = fix;
            append(0, 0, fix.getAccuracy());
            return;
        }
        float distance = previous.distanceTo(fix);
        if (distance < Math.max(1.5, fix.getAccuracy() * 0.5)) return;
        float fromStart = origin.distanceTo(fix);
        double angle = Math.toRadians(origin.bearingTo(fix));
        previous = fix;
        append(fromStart * Math.sin(angle), fromStart * Math.cos(angle), fix.getAccuracy());
    }

    @Override public void onSensorChanged(SensorEvent event) {
        if (!walking || !indoor) return;
        int type = event.sensor.getType();
        if (type == Sensor.TYPE_STEP_DETECTOR) {
            recordStep(event.timestamp);
            return;
        }
        if (type != Sensor.TYPE_ACCELEROMETER) {
            SensorManager.getRotationMatrixFromVector(rotation, event.values);
            float[] aligned = rotation;
            switch (getWindowManager().getDefaultDisplay().getRotation()) {
                case Surface.ROTATION_90:
                    SensorManager.remapCoordinateSystem(rotation, SensorManager.AXIS_Y, SensorManager.AXIS_MINUS_X, screenRotation);
                    aligned = screenRotation;
                    break;
                case Surface.ROTATION_180:
                    SensorManager.remapCoordinateSystem(rotation, SensorManager.AXIS_MINUS_X, SensorManager.AXIS_MINUS_Y, screenRotation);
                    aligned = screenRotation;
                    break;
                case Surface.ROTATION_270:
                    SensorManager.remapCoordinateSystem(rotation, SensorManager.AXIS_MINUS_Y, SensorManager.AXIS_X, screenRotation);
                    aligned = screenRotation;
                    break;
            }
            if (Math.hypot(aligned[1], aligned[4]) < 0.7) {
                headingReady = false;
                status.setText("Hold the tablet flat with its top edge facing forward.");
                return;
            }
            heading = Math.atan2(aligned[1], aligned[4]);
            headingReady = true;
            if (samples.length() == 0) append(0, 0, 0);
            return;
        }
        double magnitude = Math.hypot(Math.hypot(event.values[0], event.values[1]), event.values[2]);
        gravity = gravity == 0 ? magnitude : gravity * 0.96 + magnitude * 0.04;
        double peak = magnitude - gravity;
        if (peak < 0.25) stepHigh = false;
        if (peak <= 1.05 || stepHigh) return;
        stepHigh = true;
        recordStep(event.timestamp);
    }

    private void recordStep(long timestamp) {
        if (!headingReady || timestamp - lastStep < 330_000_000L) return;
        lastStep = timestamp;
        append(x + stepLength * Math.sin(heading), y + stepLength * Math.cos(heading), 0);
    }

    @Override public void onAccuracyChanged(Sensor sensor, int accuracy) { }
    @Override public void onProviderEnabled(String provider) { }
    @Override public void onProviderDisabled(String provider) { if (walking && !indoor) interruptWalk(); }
    @Override public void onStatusChanged(String provider, int status, Bundle extras) { }

    private void append(double east, double north, double accuracy) {
        walked += Math.hypot(east - x, north - y);
        x = east;
        y = north;
        JSONArray sample = new JSONArray();
        try {
            sample.put(Math.round(x * 100) / 100.0).put(Math.round(y * 100) / 100.0)
                .put(Math.round(accuracy * 10) / 10.0).put("");
        } catch (JSONException invalid) { return; }
        samples.put(sample);
        status.setText(String.format(NZ, "Recording · %.0f m walked · %.1f m from start%s",
            walked, Math.hypot(x, y), indoor ? "" : String.format(NZ, " · GPS ±%.0f m", accuracy)));
        if (samples.length() == MAX_SAMPLES) {
            finishWalk();
            return;
        }
        refresh();
    }

    private void mark(String type) {
        try {
            JSONArray sample = samples.getJSONArray(samples.length() - 1);
            if (!sample.getString(3).isEmpty()) {
                status.setText("Walk a little further to record another marker.");
                return;
            }
            sample.put(3, type);
            status.setText("pit".equals(type) ? "Pit marked. Keep walking the centreline." : "Coil marked. Keep walking the centreline.");
            preview.invalidate();
        } catch (JSONException ignored) { }
    }

    private void releaseSensors() {
        walking = false;
        if (sensors != null) sensors.unregisterListener(this);
        if (!indoor && locations != null) locations.removeUpdates(this);
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    private void finishWalk() {
        if (walked < 18 || Math.hypot(x, y) > Math.min(25, walked * (indoor ? 0.25 : 0.18))) {
            if (samples.length() < MAX_SAMPLES) {
                status.setText("Keep walking until you return to the starting coil.");
                return;
            }
            interruptWalk();
            return;
        }
        releaseSensors();
        try {
            getPreferences(MODE_PRIVATE).edit().putString("draft", draft().toString()).apply();
            status.setText("Walk saved on this device. Send it when connected to the timing PC.");
        } catch (JSONException invalid) { status.setText("Could not save the walk."); }
        refresh();
    }

    private JSONObject draft() throws JSONException {
        return new JSONObject().put("command", "track-walk").put("capture", capture)
            .put("method", indoor ? "indoor" : "gps").put("samples", samples);
    }

    private void interruptWalk() {
        releaseSensors();
        samples = new JSONArray();
        status.setText("Walk interrupted. Return to the coil to start again.");
        refresh();
    }

    @Override protected void onPause() {
        if (walking) interruptWalk();
        super.onPause();
    }

    private void upload() {
        String pairing = getIntent().getStringExtra("pairing");
        if (pairing == null) {
            status.setText("Pair the helper with the timing PC, then reopen this screen to send the saved walk.");
            return;
        }
        byte[] bytes;
        try { bytes = draft().toString().getBytes(StandardCharsets.UTF_8); }
        catch (JSONException invalid) { return; }
        uploading = true;
        status.setText("Sending draft…");
        refresh();
        new Thread(() -> {
            String feedback;
            try { feedback = sendDraft(URI.create(pairing), bytes); }
            catch (Exception error) { feedback = "Could not reach the timing PC. The walk is saved here for retry."; }
            String notice = feedback;
            runOnUiThread(() -> {
                if (isDestroyed()) return;
                uploading = false;
                status.setText(notice);
                refresh();
            });
        }, "track-walk-upload").start();
    }

    private String sendDraft(URI pairing, byte[] bytes) throws Exception {
        URL url = new URL("http", pairing.getHost(), pairing.getPort(), "/track-walk");
        Network local = null;
        boolean usb = "127.0.0.1".equals(pairing.getHost());
        if (!usb) {
            ConnectivityManager manager = getSystemService(ConnectivityManager.class);
            for (Network network : manager.getAllNetworks()) {
                NetworkCapabilities caps = manager.getNetworkCapabilities(network);
                if (caps != null && (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                        || caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))) { local = network; break; }
            }
            if (local == null) return "Join the track Wi-Fi to send the saved walk.";
        }
        HttpURLConnection client = (HttpURLConnection) (usb ? url.openConnection(Proxy.NO_PROXY) : local.openConnection(url, Proxy.NO_PROXY));
        try {
            client.setRequestMethod("POST");
            client.setInstanceFollowRedirects(false);
            client.setConnectTimeout(2500);
            client.setReadTimeout(4000);
            client.setRequestProperty("Authorization", "Bearer " + pairing.getRawFragment());
            client.setRequestProperty("Content-Type", "application/json");
            client.setDoOutput(true);
            client.setFixedLengthStreamingMode(bytes.length);
            try (java.io.OutputStream out = client.getOutputStream()) { out.write(bytes); }
            int code = client.getResponseCode();
            try (InputStream in = code == 200 ? client.getInputStream() : client.getErrorStream()) {
                ByteArrayOutputStream body = new ByteArrayOutputStream();
                byte[] buffer = new byte[1024];
                int count;
                while (in != null && (count = in.read(buffer)) != -1) {
                    if (body.size() + count > 262144) throw new java.io.IOException("Response too large");
                    body.write(buffer, 0, count);
                }
                JSONObject response = new JSONObject(body.toString("UTF-8"));
                return code == 200 ? response.optString("assignment_notice", "Walk received.")
                    : response.optString("error", "The timing PC could not save the walk.");
            }
        } finally { client.disconnect(); }
    }

    private final class WalkPreview extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        WalkPreview() { super(TrackWalkActivity.this); }

        @Override protected void onDraw(Canvas canvas) {
            canvas.drawColor(0xff141e2a);
            if (samples.length() == 0) return;
            double minX = 0, minY = 0, maxX = 0, maxY = 0;
            for (int i = 0; i < samples.length(); i++) {
                JSONArray point = samples.optJSONArray(i);
                minX = Math.min(minX, point.optDouble(0)); maxX = Math.max(maxX, point.optDouble(0));
                minY = Math.min(minY, point.optDouble(1)); maxY = Math.max(maxY, point.optDouble(1));
            }
            int pad = dp(16);
            double scale = Math.max(0, Math.min((getWidth() - 2.0 * pad) / Math.max(1, maxX - minX),
                (getHeight() - 2.0 * pad) / Math.max(1, maxY - minY)));
            float oldX = 0, oldY = 0;
            paint.setStrokeWidth(dp(3));
            for (int i = 0; i < samples.length(); i++) {
                JSONArray point = samples.optJSONArray(i);
                float px = (float) (getWidth() / 2.0 + (point.optDouble(0) - (maxX + minX) / 2) * scale);
                float py = (float) (getHeight() / 2.0 - (point.optDouble(1) - (maxY + minY) / 2) * scale);
                paint.setColor(0xff76a8ce);
                if (i > 0) canvas.drawLine(oldX, oldY, px, py, paint);
                if (i == 0 || !point.optString(3).isEmpty() || i == samples.length() - 1) {
                    paint.setColor("pit".equals(point.optString(3)) ? 0xff67c8ad : 0xffffcc53);
                    canvas.drawCircle(px, py, dp(4), paint);
                }
                oldX = px;
                oldY = py;
            }
        }
    }
}
