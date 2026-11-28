package nz.indoorraceway.customer;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.provider.MediaStore;
import android.view.View;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebChromeClient;
import android.webkit.ValueCallback;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import nz.indoorraceway.control.ScanActivity;
import java.net.URI;

public final class CustomerActivity extends Activity {
    private static final int NAVY = 0xff121922;
    private static final int AMBER = 0xffffcc53;
    private WebView form;
    private TextView message;
    private URI registration;
    private ValueCallback<Uri[]> photoCallback;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().setStatusBarColor(NAVY);
        getWindow().setNavigationBarColor(NAVY);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setBackgroundColor(NAVY);
        LinearLayout actions = new LinearLayout(this);
        actions.setPadding(dp(12), dp(8), dp(12), dp(8));
        addButton(actions, "Scan venue or helmet QR", view -> scan());
        addButton(actions, "Enter link", view -> {
            EditText link = new EditText(this);
            link.setHint("Registration link");
            link.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
            new AlertDialog.Builder(this).setTitle("Indoor Raceway registration").setView(link)
                .setPositiveButton("Open", (dialog, which) -> open(link.getText().toString()))
                .setNegativeButton("Cancel", null).show();
        });
        page.addView(actions);
        message = new TextView(this);
        message.setPadding(dp(16), dp(10), dp(16), dp(10));
        message.setTextSize(16);
        message.setTextColor(0xffdce4ee);
        page.addView(message);
        form = new WebView(this);
        form.setBackgroundColor(NAVY);
        form.getSettings().setAllowFileAccess(false);
        form.getSettings().setAllowContentAccess(false);
        form.getSettings().setUserAgentString(form.getSettings().getUserAgentString() + " IndoorRacewayCustomer/1.1");
        form.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (photoCallback != null) photoCallback.onReceiveValue(null);
                photoCallback = callback;
                if (registration == null || params.getMode() != FileChooserParams.MODE_OPEN) {
                    finishPhoto(null);
                } else if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                    takePhoto();
                } else {
                    requestPermissions(new String[]{Manifest.permission.CAMERA}, 4);
                }
                return true;
            }
        });
        form.setDownloadListener((url, userAgent, disposition, type, length) -> openPassDownload(android.net.Uri.parse(url)));
        form.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (registration == null) return true;
                android.net.Uri link = request.getUrl();
                if (!"http".equals(link.getScheme()) || !registration.getHost().equals(link.getHost())
                        || registration.getPort() != link.getPort()) return true;
                String token = registration.getRawPath().substring("/register/".length());
                String path = link.getPath();
                if (openPassDownload(link)) return true;
                return !(registration.getRawPath().equals(path) || ("/new-profile/" + token).equals(path)
                    || (path != null && path.matches("/register/" + token + "/helmet/[0-9a-f]{32}")));
            }
            @Override public void onPageStarted(WebView view, String url, Bitmap icon) {
                message.setVisibility(View.GONE);
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showMessage("Join the venue Wi-Fi, then scan the registration QR again.");
                    form.setVisibility(View.GONE);
                }
            }
            @Override public void onPageFinished(WebView view, String url) {
                android.webkit.CookieManager.getInstance().flush();
            }
        });
        page.addView(form, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(page);
        String savedLink = getPreferences(MODE_PRIVATE).getString("registration", "");
        if (!savedLink.isEmpty()) open(savedLink);
        else {
            form.setVisibility(View.GONE);
            showMessage("Scan the registration QR at Indoor Raceway to create your driver profile.");
        }
    }

    private void addButton(LinearLayout row, String title, View.OnClickListener listener) {
        Button button = new Button(this);
        button.setText(title);
        button.setTextColor(AMBER);
        button.setOnClickListener(listener);
        row.addView(button, new LinearLayout.LayoutParams(0, dp(55), 1));
    }

    private int dp(int value) {
        return Math.round(getResources().getDisplayMetrics().density * value);
    }

    private void scan() {
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startActivityForResult(new Intent(this, ScanActivity.class)
                .putExtra("prompt", "Scan the venue or helmet QR")
                .putExtra("pattern", "http://[^/]+/register/[A-Za-z0-9_-]{32}(/helmet/[0-9a-f]{32})?"), 2);
        } else {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, 1);
        }
    }

    @Override public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(request, permissions, results);
        boolean granted = results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED;
        if (request == 1 && granted) scan();
        if (request == 4) {
            if (granted && photoCallback != null) takePhoto();
            else finishPhoto(null);
        }
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == 2 && result == RESULT_OK && data != null) open(data.getStringExtra("pairing"));
        if (request == 3) {
            Uri photo = DriverPhotoProvider.photoUri(this);
            revokeUriPermission(photo, Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            finishPhoto(result == RESULT_OK && DriverPhotoProvider.photoFile(this).length() > 0 ? photo : null);
        }
    }

    private void takePhoto() {
        Uri photo = DriverPhotoProvider.photoUri(this);
        DriverPhotoProvider.photoFile(this).delete();
        Intent capture = new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT, photo);
        capture.setClipData(ClipData.newRawUri("Driver photo", photo));
        capture.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        try {
            startActivityForResult(capture, 3);
        } catch (android.content.ActivityNotFoundException missing) {
            finishPhoto(null);
            showMessage("A camera app is needed to take a photo.");
        }
    }

    private void finishPhoto(Uri photo) {
        if (photoCallback != null) {
            photoCallback.onReceiveValue(photo == null ? null : new Uri[]{photo});
            photoCallback = null;
        }
    }

    private void showMessage(String text) {
        message.setText(text);
        message.setVisibility(View.VISIBLE);
    }

    private boolean openPassDownload(android.net.Uri link) {
        if (registration == null || !"http".equals(link.getScheme()) ||
                !registration.getHost().equals(link.getHost()) || registration.getPort() != link.getPort()) return false;
        String token = registration.getRawPath().substring("/register/".length());
        String path = link.getPath();
        if (path == null || !path.matches("/save-pass/" + token + "/IR-D-[A-F0-9]{10}")) return false;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, link));
        } catch (android.content.ActivityNotFoundException missing) {
            showMessage("Take a screenshot of your driver QR to keep it on this phone.");
        }
        return true;
    }

    private void open(String value) {
        try {
            URI candidate = URI.create(value == null ? "" : value.trim());
            String host = candidate.getHost();
            if (!"http".equals(candidate.getScheme()) || host == null || candidate.getPort() < 1 ||
                candidate.getPort() > 65535 || candidate.getRawUserInfo() != null || candidate.getRawQuery() != null ||
                candidate.getRawFragment() != null || !candidate.getRawPath().matches("/register/[A-Za-z0-9_-]{32}(/helmet/[0-9a-f]{32})?")) {
                throw new IllegalArgumentException();
            }
            String[] segments = host.split("\\.", -1);
            if (segments.length != 4) throw new IllegalArgumentException();
            int[] ip = new int[4];
            for (int i = 0; i < 4; i++) {
                if (!segments[i].matches("0|[1-9][0-9]{0,2}")) throw new IllegalArgumentException();
                ip[i] = Integer.parseInt(segments[i]);
                if (ip[i] > 255) throw new IllegalArgumentException();
            }
            if (!(ip[0] == 10 || (ip[0] == 192 && ip[1] == 168) || (ip[0] == 172 && ip[1] >= 16 && ip[1] <= 31))) {
                throw new IllegalArgumentException();
            }
            registration = candidate.resolve(candidate.getRawPath().split("/helmet/", 2)[0]);
            getPreferences(MODE_PRIVATE).edit().putString("registration", registration.toString()).apply();
            form.setVisibility(View.VISIBLE);
            form.loadUrl(candidate.toString());
        } catch (IllegalArgumentException invalid) {
            showMessage("Use the customer registration QR shown at Indoor Raceway.");
        }
    }
}
