package nz.indoorraceway.control;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.DragEvent;
import android.view.View;
import android.widget.Button;
import android.widget.ArrayAdapter;
import android.widget.AdapterView;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import org.json.JSONObject;
import org.json.JSONArray;
import org.json.JSONException;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class MainActivity extends Activity {
    private static final int INK = 0xfff4f6fa, MUTED = 0xffa9b5c5, AMBER = 0xffffcc53;
    private static final int SURFACE = 0xff202b39, BASE = 0xff121922;
    private static final String PAIRING_STORE = "track_connection";
    private static final int CONTROL_HEIGHT = 72;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final Map<String, Button> buttons = new LinkedHashMap<>();
    private final Map<TextView, OfflineTimer> liveTimers = new LinkedHashMap<>();
    private final Runnable poll = new Runnable() {
        public void run() {
            if (state != null && SystemClock.elapsedRealtime() - lastReply > 2500) {
                state = null;
                queuedCommand = null;
                connection.setText("Race Control · Reconnecting");
                connection.setTextColor(AMBER);
                paintControls();
            }
            if (pairing != null && !pairingRejected && !busy && SystemClock.elapsedRealtime() >= nextAttempt) request(null);
            ui.postDelayed(this, 550);
        }
    };
    private final Runnable clockTick = new Runnable() {
        public void run() {
            if (state == null) paintOfflineTimer();
            else paintSynchronizedTimers();
            ui.postDelayed(this, 100);
        }
    };
    private URI pairing;
    private boolean busy;
    private boolean sendingCommand;
    private boolean pairingRejected;
    private int retryDelay = 1000;
    private long nextAttempt;
    private JSONObject queuedCommand;
    private long generation;
    private long lastReply;
    private OfflineTimer lastHostTimer;
    private OfflineTimer manualHostTimer;
    private long clockCapturedAt;
    private boolean synchronizedClock;
    private int flashElapsed, flashDuration, flashStep;
    private String flashText = "00:00";
    private TextView connection, session, phase, timer, feedback;
    private Button targetButton;
    private Button bookingsButton;
    private Button groupsButton;
    private Button kartsButton;
    private Button driversButton;
    private Button setupButton, resultsButton, assignButton, lapKartsButton;
    private Button editSetButton;
    private String driverScanPhase;
    private String helmetPhase, scannedHelmet, scannedDriver;
    private boolean includeDriverQr;
    private Button clockLock;
    private LinearLayout clockReadout, clockEditActions;
    private TextView manualClockReadout;
    private final TextView[] clockDigits = new TextView[5];
    private TextView clockSeparator;
    private String clockEditPhase;
    private TextView trackStatus;
    private LinearLayout controls, trackStatusPanel;
    private LinearLayout liveTiming;
    private Button viewTrack;
    private LinearLayout navigationHost;
    private final Map<String, Button> navigationButtons = new LinkedHashMap<>();
    private final Map<String, String> navigationLabels = new LinkedHashMap<>();
    private String lastNavigation = null;
    private LinearLayout sectionsHost;
    private final Map<String, LinearLayout> mainSections = new LinkedHashMap<>();
    private String lastSections;
    private boolean helperMode;
    private String lastLiveTiming;
    private JSONObject state;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().setStatusBarColor(BASE);
        getWindow().setNavigationBarColor(BASE);
        getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(BASE);
        LinearLayout page = column();
        page.setPadding(dp(20), dp(16), dp(20), dp(20));
        scroll.addView(page);
        setContentView(scroll);
        try (InputStream asset = getAssets().open("indoorraceway-logo.png")) {
            ImageView logo = new ImageView(this);
            logo.setImageDrawable(Drawable.createFromStream(asset, "indoorraceway-logo.png"));
            logo.setScaleType(ImageView.ScaleType.FIT_CENTER);
            logo.setContentDescription("Indoor Raceway Porirua");
            page.addView(logo, new LinearLayout.LayoutParams(-1, dp(88)));
        } catch (java.io.IOException missing) {
            addText(page, "Indoor Raceway", 25, INK, true, 0);
        }
        connection = addText(page, "Race Control · Disconnected", 14, MUTED, false, 2);
        navigationHost = column();
        page.addView(navigationHost);
        Button settings = button("Settings", AMBER);
        settings.setOnClickListener(v -> showSettings());
        viewTrack = button("Live Timing", INK);
        groupsButton = button("Groups", INK);
        groupsButton.setOnClickListener(v -> showGroups());
        kartsButton = button("Karts", INK);
        kartsButton.setOnClickListener(v -> showKarts());
        driversButton = button("Driver / Helmet QR", INK);
        driversButton.setOnClickListener(v -> showDriverScans());
        setupButton = button("Set up Race", INK);
        resultsButton = button("Results", INK);
        assignButton = button("Assign Driver", INK);
        lapKartsButton = button("Race Karts", INK);
        String[] ids = {"settings", "live", "groups", "fleet", "scan", "setup", "results", "assign", "lap_karts"};
        Button[] navButtons = {settings, viewTrack, groupsButton, kartsButton, driversButton,
                               setupButton, resultsButton, assignButton, lapKartsButton};
        for (int i = 0; i < ids.length; i++) {
            navigationButtons.put(ids[i], navButtons[i]);
            navigationLabels.put(ids[i], navButtons[i].getText().toString());
        }
        setupButton.setOnClickListener(v -> setupRace());
        resultsButton.setOnClickListener(v -> chooseResult());
        assignButton.setOnClickListener(v -> chooseKartDriver());
        lapKartsButton.setOnClickListener(v -> chooseLapKarts());
        feedback = addText(page, "", 13, AMBER, false, 4);

        sectionsHost = column();
        page.addView(sectionsHost);
        LinearLayout clock = column();
        clock.setBackground(box(SURFACE, 12));
        clock.setPadding(dp(16), dp(14), dp(16), dp(12));
        LinearLayout.LayoutParams clockParams = new LinearLayout.LayoutParams(-1, -2);
        clockParams.topMargin = dp(16);
        sectionsHost.addView(clock, clockParams);
        mainSections.put("clock", clock);
        session = addText(clock, "No session loaded", 22, INK, true, 0);
        phase = addText(clock, "", 14, MUTED, false, 3);
        timer = addText(clock, "--:--", 54, AMBER, true, 4);
        timer.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        timer.setGravity(Gravity.CENTER);
        manualClockReadout = addText(clock, "", 16, INK, true, 4);
        manualClockReadout.setGravity(Gravity.CENTER);
        manualClockReadout.setVisibility(android.view.View.GONE);
        clockLock = button("Unlock Clock", AMBER);
        clockLock.setOnClickListener(v -> toggleClockLock());
        buildClockEditor(clock);
        controls = column();
        clock.addView(controls);
        addRow(controls, new String[]{"start", "pause", "finish"}, new String[]{"Start", "Stop", "Finish"},
            new int[]{AMBER, INK, INK});
        addRow(controls, new String[]{"hold"}, new String[]{"Hold race · Red"}, new int[]{0xffff9c96});
        addRow(controls, new String[]{"reset"}, new String[]{"Reset Clock"}, new int[]{INK});
        LinearLayout trackSignals = section(controls, "Track signal");
        addSignals(trackSignals);
        LinearLayout kartSlowdown = section(controls, "Kart slowdown");
        targetButton = button("Kart target", INK);
        kartSlowdown.addView(targetButton, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        targetButton.setOnClickListener(v -> chooseTarget());
        addRow(kartSlowdown, new String[]{"speed1", "speed2", "speed3", "speed4"},
            new String[]{"2100", "2500", "3000", "4000"}, new int[]{AMBER, AMBER, AMBER, AMBER});
        addRow(kartSlowdown, new String[]{"normal", "stop-karts"}, new String[]{"Normal", "Stop"},
            new int[]{INK, 0xffff9c96});
        addText(kartSlowdown, "Lights and slowdown are software indicators only.", 13, MUTED, false, 2);
        addRow(controls, new String[]{"next"}, new String[]{"Next phase"}, new int[]{AMBER});
        editSetButton = button("Set Laps", AMBER);
        controls.addView(editSetButton, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        editSetButton.setOnClickListener(v -> editGrandPrixLaps());
        editSetButton.setVisibility(android.view.View.GONE);
        bookingsButton = button("Load scheduled race", INK);
        controls.addView(bookingsButton, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        bookingsButton.setOnClickListener(v -> chooseBooking());
        trackStatusPanel = section(sectionsHost, "Live Timing");
        mainSections.put("track", trackStatusPanel);
        trackStatus = addText(trackStatusPanel, "", 17, INK, false, 6);
        liveTiming = column();
        trackStatusPanel.addView(liveTiming);
        trackStatusPanel.setVisibility(android.view.View.GONE);
        viewTrack.setOnClickListener(view -> {
            boolean show = trackStatusPanel.getVisibility() != android.view.View.VISIBLE;
            trackStatusPanel.setVisibility(show ? android.view.View.VISIBLE : android.view.View.GONE);
            controls.setVisibility(show ? android.view.View.GONE : android.view.View.VISIBLE);
            if (show) lockClock();
            clockLock.setVisibility(show ? android.view.View.GONE : android.view.View.VISIBLE);
            paintNavigationLabels();
            scroll.scrollTo(0, 0);
        });
        String remembered = getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).getString("endpoint", null);
        String cachedNavigation = getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).getString("navigation", "");
        String cachedSections = getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).getString("sections", "");
        try {
            renderNavigation(cachedNavigation.isEmpty() ? null : new JSONArray(cachedNavigation));
        } catch (JSONException invalid) {
            renderNavigation(null);
        }
        try {
            renderSections(cachedSections.isEmpty() ? null : new JSONArray(cachedSections));
        } catch (JSONException invalid) {
            renderSections(null);
        }
        if (remembered != null) {
            try {
                pairing = validatedPairing(remembered);
                pairingRejected = getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).getBoolean("rejected", false);
                connection.setText(pairingRejected ? "Race Control · Pair again" : "Race Control · Reconnecting");
                if (pairingRejected) feedback.setText("Open Settings to scan a new pairing QR.");
            } catch (IllegalArgumentException invalid) {
                getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).edit().clear().apply();
            }
        }
        paintControls();
    }

    private LinearLayout column() {
        LinearLayout view = new LinearLayout(this);
        view.setOrientation(LinearLayout.VERTICAL);
        return view;
    }

    private void renderNavigation(JSONArray configured) {
        String signature = (helperMode ? "helper:" : "operator:") + (configured == null ? "" : configured.toString());
        if (signature.equals(lastNavigation)) return;
        lastNavigation = signature;
        for (Button button : navigationButtons.values()) {
            if (button.getParent() instanceof LinearLayout) ((LinearLayout) button.getParent()).removeView(button);
        }
        navigationHost.removeAllViews();
        if (configured == null) {
            configured = new JSONArray();
            for (String id : navigationButtons.keySet()) {
                configured.put(new JSONArray().put(id).put(navigationLabels.get(id)));
            }
        }
        LinearLayout row = null;
        int inRow = 0;
        for (int i = 0; i < configured.length(); i++) {
            JSONArray item = configured.optJSONArray(i);
            if (item == null) continue;
            String id = item.optString(0);
            Button button = navigationButtons.get(id);
            if (button == null || button.getParent() != null
                    || (helperMode && (id.equals("fleet") || id.equals("results")))) continue;
            if (row == null || inRow == 3) {
                row = new LinearLayout(this);
                navigationHost.addView(row, new LinearLayout.LayoutParams(-1, -2));
                inRow = 0;
            }
            navigationLabels.put(id, item.optString(1));
            button.setText(navigationLabels.get(id));
            row.addView(button, new LinearLayout.LayoutParams(0, dp(CONTROL_HEIGHT), 1));
            inRow++;
        }
        paintNavigationLabels();
    }

    private void paintNavigationLabels() {
        viewTrack.setText(trackStatusPanel.getVisibility() == android.view.View.VISIBLE
            ? "Race controls" : navigationLabels.get("live"));
    }

    private void renderSections(JSONArray configured) {
        String signature = configured == null ? "" : configured.toString();
        if (signature.equals(lastSections)) return;
        lastSections = signature;
        sectionsHost.removeAllViews();
        if (configured == null) {
            for (LinearLayout section : mainSections.values()) sectionsHost.addView(section);
            return;
        }
        for (int i = 0; i < configured.length(); i++) {
            JSONArray item = configured.optJSONArray(i);
            if (item == null) continue;
            String id = item.optString(0);
            LinearLayout section = mainSections.get(id);
            if (section == null || section.getParent() != null) continue;
            if (!id.equals("clock")) ((TextView) section.getChildAt(0)).setText(item.optString(1));
            sectionsHost.addView(section);
        }
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable box(int fill, int radius) {
        GradientDrawable background = new GradientDrawable();
        background.setColor(fill);
        background.setCornerRadius(dp(radius));
        return background;
    }

    private LinearLayout section(LinearLayout page, String title) {
        LinearLayout section = column();
        section.setBackground(box(SURFACE, 12));
        section.setPadding(dp(12), dp(8), dp(12), dp(8));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(12);
        page.addView(section, params);
        addText(section, title, 18, INK, true, 0);
        return section;
    }

    private TextView addText(LinearLayout parent, String text, int size, int color, boolean bold, int top) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(size);
        view.setTextColor(color);
        if (bold) view.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(top);
        parent.addView(view, params);
        return view;
    }

    private Button button(String title, int color) {
        Button view = new Button(this);
        view.setText(title);
        view.setAllCaps(false);
        view.setMinWidth(0);
        view.setMinimumWidth(0);
        view.setPadding(dp(4), 0, dp(4), 0);
        view.setBackgroundTintList(ColorStateList.valueOf(SURFACE));
        view.setTextColor(color);
        view.setTextSize(getResources().getConfiguration().screenWidthDp >= 600 ? 22 : 18);
        return view;
    }

    private void addRow(LinearLayout parent, String[] commands, String[] labels, int[] colors) {
        int columns = getResources().getConfiguration().screenWidthDp >= 600 ? 4 : 2;
        LinearLayout row = null;
        for (int i = 0; i < commands.length; i++) {
            if (i % columns == 0) {
                row = new LinearLayout(this);
                parent.addView(row, new LinearLayout.LayoutParams(-1, -2));
            }
            String command = commands[i];
            Button view = button(labels[i], colors[i]);
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, dp(CONTROL_HEIGHT), 1);
            if (i % columns != 0) params.leftMargin = dp(8);
            row.addView(view, params);
            buttons.put(command, view);
            view.setOnClickListener(v -> {
                if ("reset".equals(command)) confirmReset();
                else if ("next".equals(command) && state != null && state.optInt("lap_target") > 0
                         && state.optInt("set_number") == 0) sendCommand("next-leg");
                else sendCommand(command);
            });
        }
    }

    private void addSignals(LinearLayout parent) {
        String[] signals = {"Green", "Yellow", "Red"};
        int[] colors = {0xff35c779, 0xffffcd43, 0xfff95757};
        int size = dp(getResources().getConfiguration().screenWidthDp >= 600 ? 88 : 68);
        LinearLayout row = new LinearLayout(this);
        row.setPadding(0, dp(8), 0, dp(4));
        parent.addView(row, new LinearLayout.LayoutParams(-1, -2));
        for (int i = 0; i < signals.length; i++) {
            String command = signals[i].toLowerCase(Locale.ROOT);
            LinearLayout cell = column();
            cell.setGravity(Gravity.CENTER);
            row.addView(cell, new LinearLayout.LayoutParams(0, -2, 1));
            Button signal = new Button(this);
            signal.setContentDescription(signals[i] + " signal");
            signal.setMinimumWidth(0);
            signal.setMinimumHeight(0);
            signal.setPadding(0, 0, 0, 0);
            signal.setBackgroundTintList(null);
            StateListDrawable states = new StateListDrawable();
            states.addState(new int[]{android.R.attr.state_selected}, signalCircle(colors[i], true));
            states.addState(new int[]{}, signalCircle(colors[i], false));
            signal.setBackground(new RippleDrawable(ColorStateList.valueOf(0x55ffffff), states, null));
            cell.addView(signal, new LinearLayout.LayoutParams(size, size));
            buttons.put(command, signal);
            signal.setOnClickListener(view -> sendCommand(command));
        }
    }

    private GradientDrawable signalCircle(int fill, boolean selected) {
        GradientDrawable circle = new GradientDrawable();
        circle.setShape(GradientDrawable.OVAL);
        circle.setColor(fill);
        if (selected) circle.setStroke(dp(4), Color.WHITE);
        return circle;
    }

    private void sendCommand(String command) {
        if (state == null || pairing == null || sendingCommand ||
                SystemClock.elapsedRealtime() - lastReply > 2500) return;
        JSONObject action = new JSONObject();
        try {
            action.put("command", command);
            if (state.has("phase_key")) action.put("phase_key", state.optString("phase_key"));
            if (command.startsWith("speed") || command.equals("normal") || command.equals("stop-karts")) {
                action.put("kart_target", state.optString("kart_target", "All karts"));
            }
        } catch (org.json.JSONException invalid) {
            feedback.setText("Could not prepare that control.");
            return;
        }
        submitAction(action);
    }

    private void submitAction(JSONObject action) {
        if (state == null || pairing == null || sendingCommand ||
                SystemClock.elapsedRealtime() - lastReply > 2500) {
            feedback.setText("Wait for a live connection to the timing PC.");
            return;
        }
        feedback.setText("Sending…");
        if (busy) {
            queuedCommand = action;
            paintControls();
        } else {
            request(action);
        }
    }

    private void showGroups() {
        JSONObject grouping = state == null ? null : state.optJSONObject("grouping");
        if (grouping == null) return;
        LinearLayout panel = column();
        panel.setPadding(dp(20), dp(8), dp(20), dp(8));
        ScrollView scroll = new ScrollView(this);
        scroll.addView(panel);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Groups").setView(scroll)
            .setNegativeButton("Done", null).create();
        if (grouping.has("next_group_minutes")) {
            int queued = grouping.optInt("next_group_minutes", 0);
            Button nextGroup = button(queued > 0 ? "Next Group · " + queued + " min queued" : "Next Group · Default", AMBER);
            panel.addView(nextGroup, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
            nextGroup.setOnClickListener(v -> {
                dialog.dismiss();
                editNextGroupDuration();
            });
        }
        boolean empty = true;
        for (String clockType : new String[]{"groups", "individuals"}) {
            JSONArray groups = grouping.optJSONArray(clockType);
            if (groups == null) continue;
            for (int i = 0; i < groups.length(); i++) {
                JSONObject group = groups.optJSONObject(i);
                if (group != null) {
                    empty = false;
                    String label = group.optString("name") + " · " + group.optInt("karts") + " karts · " +
                        group.optString("remaining");
                    LinearLayout card = column();
                    card.setPadding(dp(6), dp(2), dp(6), dp(2));
                    GradientDrawable outline = new GradientDrawable();
                    outline.setColor(SURFACE);
                    outline.setCornerRadius(dp(8));
                    outline.setStroke(dp(1), MUTED);
                    card.setBackground(outline);
                    LinearLayout.LayoutParams cardLayout = new LinearLayout.LayoutParams(-1, -2);
                    cardLayout.bottomMargin = dp(8);
                    panel.addView(card, cardLayout);
                    if (group.has("duration")) {
                        Button edit = button(label, INK);
                        card.addView(edit, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
                        edit.setOnClickListener(v -> {
                            dialog.dismiss();
                            editGroupTime(group);
                        });
                    } else {
                        addText(card, label, 16, INK, false, 4);
                    }
                    if (group.optBoolean("supports_rules")) {
                        Button rules = button("Race Settings", AMBER);
                        card.addView(rules, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
                        rules.setOnClickListener(v -> {
                            dialog.dismiss();
                            editGroupRules(group);
                        });
                    }
                    if (group.has("roster_id")) addKartRosterButtons(card, group, dialog);
                    JSONArray members = group.optJSONArray("members");
                    if (members != null && members.length() > 0) {
                        StringBuilder roster = new StringBuilder();
                        for (int member = 0; member < members.length(); member++) {
                            if (member > 0) roster.append(", ");
                            roster.append(members.optString(member));
                        }
                        addText(card, roster.toString(), 15, MUTED, false, 4);
                    }
                }
            }
        }
        if (empty) addText(panel, "No group or individual clocks", 16, MUTED, false, 0);
        for (boolean walkIn : new boolean[]{true, false}) {
            Button add = button(walkIn ? "Add Kart or Group Clock" : "Group Live Karts", AMBER);
            panel.addView(add, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
            JSONArray choices = grouping.optJSONArray(walkIn ? "walk_in" : "live");
            add.setEnabled(choices != null && choices.length() >= (walkIn ? 1 : 2));
            add.setOnClickListener(v -> {
                dialog.dismiss();
                editGroup(walkIn);
            });
        }
        dialog.show();
    }

    private void addKartRosterButtons(LinearLayout form, JSONObject group, AlertDialog parent) {
        LinearLayout row = new LinearLayout(this);
        form.addView(row);
        for (boolean swap : new boolean[]{true, false}) {
            Button button = button(swap ? "Kart Swap" : "Add Kart", AMBER);
            row.addView(button, new LinearLayout.LayoutParams(0, dp(CONTROL_HEIGHT), 1));
            button.setOnClickListener(v -> {
                if (parent != null) parent.dismiss();
                showKartRosterPicker(group, swap);
            });
        }
    }

    private void showKartRosterPicker(JSONObject group, boolean swap) {
        if (state == null) return;
        JSONObject grouping = state.optJSONObject("grouping");
        JSONArray roster = group.optJSONArray("roster");
        JSONArray choices = grouping == null ? null : grouping.optJSONArray("kart_swap_options");
        if (roster == null || choices == null) return;
        ArrayList<JSONObject> incoming = new ArrayList<>();
        ArrayList<String> labels = new ArrayList<>();
        for (int i = 0; i < choices.length(); i++) {
            JSONObject kart = choices.optJSONObject(i);
            if (kart == null) continue;
            boolean alreadyInGroup = false;
            for (int j = 0; j < roster.length(); j++) {
                JSONObject member = roster.optJSONObject(j);
                if (member != null && member.optString("id").equals(kart.optString("id"))) alreadyInGroup = true;
            }
            if (alreadyInGroup) continue;
            incoming.add(kart);
            labels.add(kart.optString("label") + (kart.optBoolean("on_track") ? " (on track)" : ""));
        }
        String title = swap ? "Kart Swap" : "Add Kart";
        if (incoming.isEmpty() || (swap && roster.length() == 0)) {
            new AlertDialog.Builder(this).setTitle(title).setMessage("No eligible karts are available.")
                .setPositiveButton("Done", null).show();
            return;
        }
        String id = group.optString("roster_id");
        String phase = state.optString("phase_key");
        java.util.function.Consumer<String> pick = outgoing -> new AlertDialog.Builder(this)
            .setTitle("Kart to put in the group").setItems(labels.toArray(new String[0]), (d, index) -> {
                if (outgoing == null) sendFields("change-group-kart", "phase_key", phase, "group_id", id,
                                               "incoming", incoming.get(index).optString("id"));
                else sendFields("change-group-kart", "phase_key", phase, "group_id", id,
                                "incoming", incoming.get(index).optString("id"), "outgoing", outgoing);
            }).setNegativeButton("Cancel", null).show();
        if (!swap) {
            pick.accept(null);
            return;
        }
        String[] members = new String[roster.length()];
        for (int i = 0; i < members.length; i++) members[i] = roster.optJSONObject(i).optString("label");
        new AlertDialog.Builder(this).setTitle("Replace kart in " + group.optString("name"))
            .setItems(members, (d, index) -> pick.accept(roster.optJSONObject(index).optString("id")))
            .setNegativeButton("Cancel", null).show();
    }

    private JSONObject findGroupRules(String id) {
        JSONObject grouping = state == null ? null : state.optJSONObject("grouping");
        JSONArray groups = grouping == null ? null : grouping.optJSONArray("groups");
        if (groups == null) return null;
        for (int i = 0; i < groups.length(); i++) {
            JSONObject group = groups.optJSONObject(i);
            if (group != null && id.equals(group.optString("id")) && group.optBoolean("supports_rules")) return group;
        }
        return null;
    }

    private void editGroupRules(JSONObject group) {
        if (state == null) return;
        String phase = state.optString("phase_key");
        String id = group.optString("id");
        int set = group.optInt("lap_set");
        JSONArray current = group.optJSONArray("lap_plan");
        final JSONArray expected = current == null ? new JSONArray() : current;
        boolean inLapMode = expected.length() > 0;
        boolean shared = group.optBoolean("shared_rules");
        JSONObject grouping = state.optJSONObject("grouping");
        JSONObject defaults = grouping == null ? null : grouping.optJSONObject("setup_defaults");
        JSONArray suggested = inLapMode || defaults == null ? expected : defaults.optJSONArray("lap");
        StringBuilder targets = new StringBuilder();
        if (suggested != null) {
            for (int i = 0; i < suggested.length(); i++) {
                if (i > 0) targets.append(", ");
                targets.append(suggested.optInt(i));
            }
        }
        if (targets.length() == 0) targets.append(10);
        LinearLayout form = column();
        form.setPadding(dp(18), dp(8), dp(18), dp(10));
        if (shared) addText(form, "These lap rules apply to the shared race.", 16, MUTED, false, 6);
        EditText laps = textField(form, "Lap targets by set, separated by commas", targets.toString(),
                                  android.text.InputType.TYPE_CLASS_TEXT);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        AlertDialog.Builder builder = new AlertDialog.Builder(this).setTitle(group.optString("name")).setView(scroll)
            .setPositiveButton(inLapMode ? "Save Lap Plan" : "Switch to Lap Mode", null)
            .setNegativeButton("Done", null);
        if (inLapMode && !shared) {
            Button time = button("Switch to Time Mode", INK);
            form.addView(time, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
            time.setOnClickListener(v -> {
                int[] options = durationOptions();
                String[] choices = new String[options.length];
                for (int i = 0; i < options.length; i++) choices[i] = options[i] + " minutes";
                AlertDialog parent = (AlertDialog) time.getTag();
                new AlertDialog.Builder(this).setTitle("Set total allotted time")
                    .setItems(choices, (pick, index) -> {
                        sendFields("edit-group-rules", "group_id", id, "phase_key", phase,
                                   "expected_set", set, "expected_plan", expected, "lap_plan", new JSONArray(),
                                   "duration", options[index] * 60);
                        parent.dismiss();
                    }).setNegativeButton("Cancel", null).show();
            });
            AlertDialog dialog = builder.create();
            time.setTag(dialog);
            showGroupRulesDialog(dialog, laps, phase, id, set, expected, shared, group.optBoolean("can_next_set"));
        } else {
            showGroupRulesDialog(builder.create(), laps, phase, id, set, expected, shared, group.optBoolean("can_next_set"));
        }
    }

    private void showGroupRulesDialog(AlertDialog dialog, EditText laps, String phase, String id, int set,
                                      JSONArray expected, boolean shared, boolean advance) {
        if (advance) dialog.setButton(AlertDialog.BUTTON_NEUTRAL, "Next Set", (d, which) ->
            sendFields("next-group-set", "group_id", id, "phase_key", phase,
                       "expected_set", set, "expected_plan", expected));
        dialog.setOnShowListener(v -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            JSONArray plan = new JSONArray();
            String[] fields = laps.getText().toString().split(",", -1);
            try {
                if (fields.length > (shared ? 1000 : 999)) throw new NumberFormatException();
                for (String part : fields) plan.put(raceNumber(part));
            } catch (NumberFormatException invalid) {
                laps.setError("Enter 1 to 999 laps for each set.");
                return;
            }
            sendFields("edit-group-rules", "group_id", id, "phase_key", phase,
                       "expected_set", set, "expected_plan", expected, "lap_plan", plan);
            dialog.dismiss();
        }));
        dialog.show();
    }

    private void editNextGroupDuration() {
        JSONObject grouping = state == null ? null : state.optJSONObject("grouping");
        if (grouping == null || !grouping.has("next_group_minutes")) return;
        int queued = grouping.optInt("next_group_minutes", 0);
        int standard = grouping.optInt("minutes", 15);
        int[] options = durationOptions();
        String[] labels = new String[options.length];
        for (int i = 0; i < options.length; i++) {
            labels[i] = options[i] + " minutes" + (options[i] == queued ? " (queued)" : "");
        }
        new AlertDialog.Builder(this).setTitle("Next Group Duration")
            .setItems(labels, (d, choice) -> sendFields("next-group-duration", "minutes", options[choice]))
            .setNeutralButton("Use Default (" + standard + " min)", (d, which) ->
                sendFields("next-group-duration", "minutes", 0))
            .setNegativeButton("Cancel", null).show();
    }

    private int[] durationOptions() {
        JSONObject grouping = state == null ? null : state.optJSONObject("grouping");
        JSONArray options = grouping == null ? null : grouping.optJSONArray("duration_options");
        if (options == null || options.length() == 0) return new int[]{10, 15, 20, 30, 45, 60};
        int[] durations = new int[options.length()];
        for (int i = 0; i < durations.length; i++) durations[i] = options.optInt(i);
        return durations;
    }

    private Spinner durationPicker(LinearLayout form, int seconds, int[] options) {
        Spinner picker = new Spinner(this);
        form.addView(picker, new LinearLayout.LayoutParams(-1, dp(56)));
        populateDurationPicker(picker, seconds, options);
        return picker;
    }

    private void populateDurationPicker(Spinner picker, int seconds, int[] options) {
        String[] labels = new String[options.length + 1];
        labels[0] = String.format(Locale.ROOT, "Current duration %02d:%02d", seconds / 60, seconds % 60);
        int selected = 0;
        for (int i = 0; i < options.length; i++) {
            labels[i + 1] = options[i] + " minutes";
            if (options[i] * 60 == seconds) selected = i + 1;
        }
        picker.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, labels));
        picker.setSelection(selected);
    }

    private void addDurationButtons(LinearLayout form, int[] options, java.util.function.IntConsumer choose) {
        LinearLayout row = null;
        for (int index = 0; index < options.length; index++) {
            if (index % 3 == 0) {
                row = new LinearLayout(this);
                form.addView(row);
            }
            int minutes = options[index];
            Button preset = button(minutes + " min", AMBER);
            row.addView(preset, new LinearLayout.LayoutParams(0, dp(56), 1));
            preset.setOnClickListener(view -> choose.accept(minutes));
        }
    }

    private void editGroupTime(JSONObject group) {
        int original = group.optInt("duration");
        boolean individual = group.optBoolean("individual");
        String clockState = group.optString("clock_state");
        LinearLayout form = column();
        form.setPadding(dp(20), dp(8), dp(20), dp(12));
        addText(form, group.optString("remaining"), 19, INK, true, 0);
        LinearLayout actions = new LinearLayout(this);
        form.addView(actions);
        boolean canSetTime = !individual || group.has("allotted_seconds");
        addText(form, canSetTime ? "Total allotted time" : "Update the timing PC to change the allotted duration.",
            15, INK, true, 6);
        int allotted = group.optInt("allotted_seconds", original);
        addText(form, String.format(Locale.ROOT, "%02d:%02d", allotted / 60, allotted % 60), 16, MUTED, false, 4);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle(group.optString("name")).setView(scroll)
            .setNegativeButton("Done", null).create();
        for (String action : new String[]{"start", "stop", "arm"}) {
            if ("arm".equals(action) && !clockState.equals("Held")) continue;
            Button button = button("start".equals(action) ? "Start" : ("stop".equals(action) ? "Stop" : "Arm First Pass"), AMBER);
            actions.addView(button, new LinearLayout.LayoutParams(0, dp(60), 1));
            button.setEnabled("start".equals(action) ? !clockState.equals("Running")
                : ("arm".equals(action) || clockState.equals("Running") || clockState.equals("Waiting")));
            button.setOnClickListener(v -> {
                try {
                    submitAction(new JSONObject().put("command", "session-clock").put("timer_id", group.optString("id"))
                        .put("action", action).put("individual", individual));
                    dialog.dismiss();
                } catch (org.json.JSONException invalid) {
                    feedback.setText("Could not prepare the clock action.");
                }
            });
        }
        if (canSetTime) addDurationButtons(form, durationOptions(), minutes -> {
            try {
                JSONObject action;
                if (individual) {
                    action = new JSONObject().put("command", "session-clock").put("timer_id", group.optString("id"))
                        .put("action", "set").put("individual", true).put("allotted", true);
                } else {
                    action = new JSONObject().put("command", "edit-group-time")
                        .put("group_id", group.optString("id")).put("expected_duration", original);
                }
                submitAction(action.put("duration", minutes * 60));
                dialog.dismiss();
            } catch (org.json.JSONException invalid) {
                feedback.setText("Could not prepare the group duration.");
            }
        });
        dialog.show();
    }

    private void editLiveDuration(JSONObject control, String label) {
        int original = control.optInt("seconds");
        int[] allotted = {original};
        LinearLayout form = column();
        form.setPadding(dp(18), dp(10), dp(18), dp(12));
        addText(form, "Total race time", 16, INK, true, 0);
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        form.addView(row);
        Button minus = button("−1 min", AMBER), plus = button("+1 min", AMBER);
        row.addView(minus, new LinearLayout.LayoutParams(0, dp(62), 1));
        TextView time = addText(row, "", 24, INK, true, 0);
        time.setGravity(Gravity.CENTER);
        time.setLayoutParams(new LinearLayout.LayoutParams(0, -2, 1));
        row.addView(plus, new LinearLayout.LayoutParams(0, dp(62), 1));
        Runnable paint = () -> time.setText(String.format(Locale.ROOT, "%02d:%02d", allotted[0] / 60, allotted[0] % 60));
        minus.setOnClickListener(view -> { allotted[0] = Math.max(1, allotted[0] - 60); paint.run(); });
        plus.setOnClickListener(view -> { allotted[0] = Math.min(59999, allotted[0] + 60); paint.run(); });
        addDurationButtons(form, durationOptions(), minutes -> { allotted[0] = minutes * 60; paint.run(); });
        paint.run();
        new AlertDialog.Builder(this).setTitle(label).setView(form).setNegativeButton("Cancel", null)
            .setPositiveButton("Set Time", (dialog, which) -> {
                if (allotted[0] != original) sendFields("set-live-duration", "kind", control.optString("kind"),
                    "timer_id", control.optString("id"), "expected_duration", original, "duration", allotted[0]);
            }).show();
    }

    private void editGroup(boolean walkIn) {
        JSONObject grouping = state == null ? null : state.optJSONObject("grouping");
        JSONArray choices = grouping == null ? null : grouping.optJSONArray(walkIn ? "walk_in" : "live");
        if (choices == null || choices.length() < (walkIn ? 1 : 2)) return;
        String phaseKey = state.optString("phase_key");
        LinearLayout form = column();
        form.setPadding(dp(20), dp(8), dp(20), dp(12));
        EditText name = textField(form, "Group name (optional)", "", android.text.InputType.TYPE_CLASS_TEXT);
        int[] durations = durationOptions();
        int defaultMinutes = grouping.optInt("minutes", 15);
        if (walkIn) addText(form, "Group duration", 15, INK, true, 2);
        Spinner minutes = walkIn ? durationPicker(form, defaultMinutes * 60, durations) : null;
        CheckBox startNow = walkIn ? kartFlag(form, "Start immediately", false) : null;
        addText(form, walkIn ? "The first crossing starts the shared countdown." :
            "Select karts using the same type of clock.", 15, MUTED, false, 6);
        CheckBox[] boxes = new CheckBox[choices.length()];
        for (int i = 0; i < choices.length(); i++) {
            JSONObject kart = choices.optJSONObject(i);
            if (kart == null) return;
            CheckBox box = new CheckBox(this);
            box.setText(kart.optString("label"));
            box.setTextSize(17);
            box.setMinHeight(dp(56));
            boxes[i] = box;
            form.addView(box);
        }
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        AlertDialog dialog = new AlertDialog.Builder(this)
            .setTitle(walkIn ? "Add Kart or Group Clock" : "Group Live Karts")
            .setView(scroll).setPositiveButton("Save Group", null).setNegativeButton("Cancel", null).create();
        dialog.setOnShowListener(v -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            String groupName = name.getText().toString().trim();
            if (groupName.length() > 64) {
                name.setError("Use up to 64 characters.");
                return;
            }
            JSONArray kartIds = new JSONArray();
            for (int i = 0; i < boxes.length; i++) {
                if (boxes[i].isChecked()) kartIds.put(choices.optJSONObject(i).optString("id"));
            }
            if (kartIds.length() < (walkIn ? 1 : 2)) {
                name.setError(walkIn ? "Select at least one kart." : "Select at least two karts.");
                return;
            }
            try {
                JSONObject action = new JSONObject().put("command", walkIn ? "create-group" : "group-live")
                    .put("name", groupName).put("kart_ids", kartIds).put("phase_key", phaseKey);
                if (minutes != null) {
                    int choice = minutes.getSelectedItemPosition() - 1;
                    int count = choice < 0 ? defaultMinutes : durations[choice];
                    action.put("minutes", count).put("start_now", startNow.isChecked());
                }
                submitAction(action);
                dialog.dismiss();
            } catch (org.json.JSONException invalid) {
                feedback.setText("Could not prepare the group.");
            }
        }));
        dialog.show();
    }

    private void showKarts() {
        JSONArray fleet = state == null ? null : state.optJSONArray("fleet");
        if (fleet == null) return;
        LinearLayout form = column();
        form.setPadding(dp(16), dp(8), dp(16), dp(8));
        EditText search = new EditText(this);
        search.setSingleLine(true);
        search.setHint("Search number, name or transponder");
        form.addView(search, new LinearLayout.LayoutParams(-1, dp(54)));
        Spinner filter = new Spinner(this);
        filter.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item,
            new String[]{"All karts", "Ready", "Out of service", "Inactive", "Needs attention"}));
        form.addView(filter, new LinearLayout.LayoutParams(-1, dp(48)));
        android.widget.ListView list = new android.widget.ListView(this);
        form.addView(list, new LinearLayout.LayoutParams(-1, dp(300)));
        ArrayList<JSONObject> matches = new ArrayList<>();
        ArrayAdapter<String> rows = new ArrayAdapter<>(this, android.R.layout.simple_list_item_1);
        list.setAdapter(rows);
        Runnable refresh = () -> {
            rows.setNotifyOnChange(false);
            rows.clear();
            matches.clear();
            String[] terms = search.getText().toString().trim().toLowerCase(Locale.ROOT).split("\\s+");
            int selected = filter.getSelectedItemPosition();
            for (int i = 0; i < fleet.length(); i++) {
                JSONObject kart = fleet.optJSONObject(i);
                if (kart == null) continue;
                int availability = !kart.optBoolean("active") ? 3 : kart.optBoolean("operational") ? 1 : 2;
                JSONArray issues = kart.optJSONArray("issues");
                boolean flagged = issues != null && issues.length() > 0;
                if (selected == 4 ? !flagged : selected > 0 && selected != availability) continue;
                String name = kart.optString("name");
                String number = kart.optString("number");
                String timing = inventoryIds(kart, "timing");
                String shutdown = inventoryIds(kart, "shutdown");
                String searchable = (number + " " + name + " " + timing + " " + shutdown).toLowerCase(Locale.ROOT);
                boolean found = true;
                for (String term : terms) {
                    if (!searchable.contains(term)) {
                        found = false;
                        break;
                    }
                }
                if (!found) continue;
                matches.add(kart);
                String status = availability == 3 ? "Inactive" : availability == 2 ? "Out of service" : "Ready";
                rows.add(name + " - " + status + (flagged ? " - Check assignments" : "")
                         + "\nNo. " + number + "   |   Timing " + timing + "   |   Shutdown " + shutdown);
            }
            rows.notifyDataSetChanged();
        };
        search.addTextChangedListener(new android.text.TextWatcher() {
            @Override public void beforeTextChanged(CharSequence text, int start, int count, int after) { }
            @Override public void onTextChanged(CharSequence text, int start, int before, int count) { refresh.run(); }
            @Override public void afterTextChanged(android.text.Editable text) { }
        });
        filter.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, android.view.View item, int index, long id) { refresh.run(); }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Kart Inventory").setView(form)
            .setPositiveButton("Add Kart", (current, which) -> editKart(new JSONObject()))
            .setNegativeButton("Done", null).create();
        list.setOnItemClickListener((parent, item, index, id) -> {
            JSONObject kart = matches.get(index);
            dialog.dismiss();
            editKart(kart);
        });
        refresh.run();
        dialog.show();
    }

    private String inventoryIds(JSONObject kart, String field) {
        JSONArray ids = kart.optJSONArray(field + "_ids");
        if (ids == null) return kart.optString(field).isEmpty() ? "-" : kart.optString(field);
        StringBuilder label = new StringBuilder();
        for (int index = 0; index < ids.length(); index++) {
            if (index > 0) label.append(", ");
            label.append(ids.optString(index));
        }
        return label.length() == 0 ? "-" : label.toString();
    }

    private void editKart(JSONObject kart) {
        LinearLayout form = column();
        form.setPadding(dp(20), dp(8), dp(20), dp(12));
        int numberType = android.text.InputType.TYPE_CLASS_NUMBER;
        EditText number = textField(form, "Kart number", kart.optString("number"), numberType);
        EditText name = textField(form, "Saved name", kart.optString("name"), android.text.InputType.TYPE_CLASS_TEXT);
        EditText timing = textField(form, "Timing transponder", kart.optString("timing"), numberType);
        EditText shutdown = textField(form, "Shutdown transponder", kart.optString("shutdown"), numberType);
        CheckBox active = kartFlag(form, "Active in fleet", kart.optBoolean("active", true));
        CheckBox operational = kartFlag(form, "In service", kart.optBoolean("operational", true));
        JSONArray issues = kart.optJSONArray("issues");
        if (issues != null) for (int i = 0; i < issues.length(); i++) {
            addText(form, issues.optString(i), 15, AMBER, false, 4);
        }
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Kart Inventory").setView(scroll)
            .setPositiveButton("Save Kart", null).setNegativeButton("Cancel", null).create();
        dialog.setOnShowListener(v -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            String kartName = name.getText().toString().trim();
            if (kartName.isEmpty() || kartName.length() > 64) {
                name.setError("Enter a kart name of up to 64 characters.");
                return;
            }
            try {
                int kartNumber = Integer.parseInt(number.getText().toString());
                if (kartNumber < 1 || kartNumber > 9999) throw new NumberFormatException();
                JSONObject profile = new JSONObject().put("id", kart.optInt("id"))
                    .put("revision", kart.optString("revision")).put("number", kartNumber).put("name", kartName)
                    .put("active", active.isChecked()).put("operational", operational.isChecked())
                    .put("timing", timing.getText().toString()).put("shutdown", shutdown.getText().toString());
                submitAction(new JSONObject().put("command", "save-kart").put("kart", profile));
                dialog.dismiss();
            } catch (NumberFormatException invalid) {
                number.setError("Use a kart number from 1 to 9999.");
            } catch (org.json.JSONException invalid) {
                feedback.setText("Could not prepare the kart.");
            }
        }));
        dialog.show();
    }

    private CheckBox kartFlag(LinearLayout form, String label, boolean checked) {
        CheckBox box = new CheckBox(this);
        box.setText(label);
        box.setTextSize(17);
        box.setChecked(checked);
        box.setMinHeight(dp(54));
        form.addView(box);
        return box;
    }

    private EditText textField(LinearLayout form, String label, String value, int inputType) {
        addText(form, label, 15, INK, true, 4);
        EditText field = new EditText(this);
        field.setInputType(inputType);
        field.setText(value);
        field.setSelectAllOnFocus(true);
        form.addView(field, new LinearLayout.LayoutParams(-1, dp(54)));
        return field;
    }

    private void chooseResult() {
        JSONArray results = state == null ? null : state.optJSONArray("results");
        if (results == null || results.length() == 0) {
            feedback.setText("No results are available.");
            return;
        }
        String[] labels = new String[results.length()];
        for (int i = 0; i < labels.length; i++) {
            JSONObject result = results.optJSONObject(i);
            labels[i] = result.optString("name") + "\n" + result.optString("start") + " · " +
                result.optInt("karts") + " karts · " + result.optInt("laps") + " laps";
        }
        new AlertDialog.Builder(this).setTitle("Results").setItems(labels, (dialog, index) ->
            sendFields("result-detail", "result_id", results.optJSONObject(index).optString("id")))
            .setNegativeButton("Done", null).show();
    }

    private void showResult(JSONObject result, boolean printColour) {
        LinearLayout panel = column();
        panel.setPadding(dp(16), dp(8), dp(16), dp(8));
        CheckBox colour = kartFlag(panel, "Colour", printColour);
        JSONArray lines = result.optJSONArray("lines");
        StringBuilder report = new StringBuilder();
        if (lines != null) {
            for (int i = 0; i < lines.length(); i++) report.append(lines.optString(i)).append("\n");
        }
        ScrollView scroll = new ScrollView(this);
        TextView copy = new TextView(this);
        copy.setText(report.toString());
        copy.setTextSize(14);
        copy.setTypeface(Typeface.MONOSPACE);
        copy.setTextIsSelectable(true);
        android.widget.HorizontalScrollView horizontal = new android.widget.HorizontalScrollView(this);
        horizontal.addView(copy);
        scroll.addView(horizontal);
        panel.addView(scroll, new LinearLayout.LayoutParams(-1, dp(280)));
        new AlertDialog.Builder(this).setTitle("Session result").setView(panel)
            .setPositiveButton("Print summary", (dialog, which) -> printMobileResult(result, false, colour.isChecked()))
            .setNeutralButton("Print extended", (dialog, which) -> printMobileResult(result, true, colour.isChecked()))
            .setNegativeButton("Done", null).show();
    }

    private void printMobileResult(JSONObject result, boolean extended, boolean colour) {
        sendFields("print-result", "result_id", result.optString("id"), "extended", extended, "colour", colour);
    }

    private void chooseKartDriver() {
        JSONObject roster = state == null ? null : state.optJSONObject("race_drivers");
        JSONArray live = roster == null ? null : roster.optJSONArray("live");
        if (live == null || live.length() == 0) return;
        String phaseKey = state.optString("phase_key");
        String[] labels = new String[live.length()];
        for (int i = 0; i < labels.length; i++) {
            JSONObject kart = live.optJSONObject(i);
            String driver = kart.optString("driver");
            labels[i] = kart.optString("kart") + (driver.isEmpty() ? "" : " · " + driver);
        }
        new AlertDialog.Builder(this).setTitle("Assign Driver").setItems(labels, (dialog, which) -> {
            JSONObject kart = live.optJSONObject(which);
            LinearLayout form = column();
            form.setPadding(dp(18), dp(8), dp(18), dp(10));
            EditText name = textField(form, "Driver name", kart.optString("driver"), android.text.InputType.TYPE_CLASS_TEXT);
            JSONArray names = roster.optJSONArray("names");
            if (names != null && names.length() > 0) {
                String[] choices = new String[names.length()];
                for (int i = 0; i < choices.length; i++) choices[i] = names.optString(i);
                Button pick = button("Choose race driver", AMBER);
                form.addView(pick, new LinearLayout.LayoutParams(-1, dp(60)));
                pick.setOnClickListener(v -> new AlertDialog.Builder(this).setTitle("Race drivers")
                    .setItems(choices, (picker, index) -> name.setText(choices[index])).show());
            }
            new AlertDialog.Builder(this).setTitle(kart.optString("kart")).setView(form)
                .setPositiveButton("Save Driver", (edit, choice) -> sendFields("assign-driver",
                    "kart_id", kart.optString("id"), "name", name.getText().toString().trim(), "phase_key", phaseKey))
                .setNegativeButton("Cancel", null).show();
        }).setNegativeButton("Done", null).show();
    }

    private void setupRace() {
        if (state == null) return;
        String phaseKey = state.optString("phase_key");
        LinearLayout form = column();
        form.setPadding(dp(18), dp(8), dp(18), dp(10));
        int text = android.text.InputType.TYPE_CLASS_TEXT;
        int number = android.text.InputType.TYPE_CLASS_NUMBER;
        EditText name = textField(form, "Race name", "", text);
        addText(form, "Race format", 15, INK, true, 4);
        Spinner format = new Spinner(this);
        ArrayAdapter<String> formats = new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item,
            new String[]{"Standard", "Enduro", "Grand Prix", "Competition"});
        format.setAdapter(formats);
        form.addView(format, new LinearLayout.LayoutParams(-1, dp(52)));
        addText(form, "Session rules", 15, INK, true, 4);
        Spinner mode = new Spinner(this);
        mode.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item,
            new String[]{"Time Mode", "Lap Mode"}));
        form.addView(mode, new LinearLayout.LayoutParams(-1, dp(52)));
        LinearLayout durationFields = column();
        LinearLayout lapFields = column();
        form.addView(durationFields);
        form.addView(lapFields);
        JSONObject grouping = state.optJSONObject("grouping");
        int standard = grouping == null ? 15 : grouping.optInt("minutes", 15);
        int[] durations = durationOptions();
        addText(durationFields, "Duration", 15, INK, true, 2);
        Spinner minutes = durationPicker(durationFields, standard * 60, durations);
        EditText laps = textField(lapFields, "Default laps per set", "10", number);
        LinearLayout setFields = column();
        lapFields.addView(setFields);
        TextView presetLabel = addText(setFields, "Grand Prix preset", 15, INK, true, 4);
        JSONObject defaults = grouping == null ? null : grouping.optJSONObject("setup_defaults");
        Spinner preset = new Spinner(this);
        JSONArray gpPlans = defaults == null ? null : defaults.optJSONArray("grand_prix_presets");
        JSONObject enduro = defaults == null ? null : defaults.optJSONObject("enduro");
        JSONArray enduroLaps = enduro == null ? null : enduro.optJSONArray("lap");
        int enduroMinutes = enduro == null ? standard : enduro.optInt("minutes", standard);
        String[] presetLabels = new String[gpPlans == null ? 1 : gpPlans.length()];
        if (gpPlans == null) presetLabels[0] = "Staff default";
        else for (int i = 0; i < presetLabels.length; i++) {
            JSONArray plan = gpPlans.optJSONArray(i);
            int count = plan.length() - 1;
            presetLabels[i] = "Preset " + (i + 1) + " - " + count + " sets + " + plan.optInt(count) + "-lap final";
        }
        preset.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, presetLabels));
        setFields.addView(preset, new LinearLayout.LayoutParams(-1, dp(52)));
        EditText setCount = textField(setFields, "Number of sets", "1", number);
        EditText overrides = textField(setFields, "Lap targets by set (optional, e.g. 10, 12, 15)", "", text);
        EditText finalLaps = textField(setFields, "Final laps", "15", number);
        String[] previousFormat = {""};
        Runnable loadDefaults = () -> {
            boolean gp = "Grand Prix".equals(previousFormat[0]);
            JSONArray plan = defaults == null ? null : defaults.optJSONArray(gp ? "grand_prix" : "lap");
            if (gp && gpPlans != null) plan = gpPlans.optJSONArray(Math.max(0, preset.getSelectedItemPosition()));
            if ("Enduro".equals(previousFormat[0]) && enduroLaps != null && enduroLaps.length() > 0) plan = enduroLaps;
            int count = plan == null ? (gp ? 3 : 1) : plan.length() - (gp ? 1 : 0);
            int first = plan == null ? 10 : plan.optInt(0, 10);
            setCount.setText(Integer.toString(Math.max(1, count)));
            laps.setText(Integer.toString(first));
            StringBuilder values = new StringBuilder();
            boolean varied = false;
            if (plan != null) {
                for (int i = 0; i < count; i++) {
                    if (i > 0) values.append(", ");
                    int target = plan.optInt(i, first);
                    values.append(target);
                    varied |= target != first;
                }
            }
            overrides.setText(varied ? values.toString() : "");
            finalLaps.setText(Integer.toString(gp && plan != null ? plan.optInt(count, 15) : 15));
        };
        loadDefaults.run();
        preset.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, android.view.View item, int index, long id) {
                if ("Grand Prix".equals(previousFormat[0])) loadDefaults.run();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });
        lapFields.setVisibility(android.view.View.GONE);
        AdapterView.OnItemSelectedListener ruleSelection = new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, android.view.View item, int index, long id) {
                String chosen = (String) format.getSelectedItem();
                boolean grandPrix = "Grand Prix".equals(chosen);
                if (!chosen.equals(previousFormat[0])) {
                    previousFormat[0] = chosen;
                    preset.setSelection(0);
                    loadDefaults.run();
                    boolean endurance = "Enduro".equals(chosen);
                    mode.setSelection(endurance && enduroLaps != null && enduroLaps.length() > 0 ? 1 : 0);
                    populateDurationPicker(minutes, (endurance ? enduroMinutes : standard) * 60, durations);
                }
                boolean lapFormat = grandPrix || "Competition".equals(chosen);
                if (lapFormat && mode.getSelectedItemPosition() != 1) mode.setSelection(1);
                mode.setEnabled(!lapFormat);
                boolean lapMode = lapFormat || mode.getSelectedItemPosition() == 1;
                durationFields.setVisibility(lapMode ? android.view.View.GONE : android.view.View.VISIBLE);
                lapFields.setVisibility(lapMode ? android.view.View.VISIBLE : android.view.View.GONE);
                int gpVisibility = grandPrix ? android.view.View.VISIBLE : android.view.View.GONE;
                presetLabel.setVisibility(gpVisibility);
                preset.setVisibility(gpVisibility);
                finalLaps.setVisibility(gpVisibility);
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        };
        format.setOnItemSelectedListener(ruleSelection);
        mode.setOnItemSelectedListener(ruleSelection);
        EditText drivers = textField(form, "Driver names (optional)", "", text);
        EditText start = textField(form, "Booking date and time (DD/MM/YYYY HH:MM)", "", text);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Set up Race").setView(scroll)
            .setPositiveButton("Load Race", null).setNeutralButton("Save Booking", null)
            .setNegativeButton("Cancel", null).create();
        dialog.setOnShowListener(v -> {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> submitRaceSetup(dialog, phaseKey,
                name, format, mode, minutes, "Enduro".equals(format.getSelectedItem()) ? enduroMinutes : standard,
                durations, laps, setCount, overrides, finalLaps, drivers, start, false));
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(button -> submitRaceSetup(dialog, phaseKey,
                name, format, mode, minutes, "Enduro".equals(format.getSelectedItem()) ? enduroMinutes : standard,
                durations, laps, setCount, overrides, finalLaps, drivers, start, true));
        });
        dialog.show();
    }

    private void submitRaceSetup(AlertDialog dialog, String phaseKey, EditText name, Spinner format, Spinner mode,
                                 Spinner minutes, int standard, int[] durations, EditText laps, EditText setCount,
                                 EditText overrides, EditText finalLaps,
                                 EditText drivers, EditText start, boolean booking) {
        if (name.getText().toString().trim().isEmpty()) {
            name.setError("Enter a race name.");
            return;
        }
        String date = booking ? start.getText().toString().trim() : "";
        if (booking && !date.matches("[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}")) {
            start.setError("Use DD/MM/YYYY HH:MM.");
            return;
        }
        boolean lapMode = mode.getSelectedItemPosition() == 1;
        try {
            int choice = minutes.getSelectedItemPosition() - 1;
            int value = lapMode ? raceNumber(laps.getText().toString()) : choice < 0 ? standard : durations[choice];
            int duration = lapMode ? 0 : value;
            int target = lapMode ? value : 0;
            JSONArray plan = new JSONArray();
            if (lapMode) {
                try {
                    int count = raceNumber(setCount.getText().toString());
                    String custom = overrides.getText().toString().trim();
                    String[] fields = custom.isEmpty() ? new String[0] : custom.split(",", -1);
                    if (fields.length > count) throw new NumberFormatException();
                    for (int i = 0; i < count; i++) {
                        plan.put(i < fields.length && !fields[i].trim().isEmpty() ? raceNumber(fields[i]) : value);
                    }
                    if ("Grand Prix".equals(format.getSelectedItem())) plan.put(raceNumber(finalLaps.getText().toString()));
                } catch (NumberFormatException invalid) {
                    overrides.setError("Use 1 to 999 for the set count and lap targets, with at most one override per set.");
                    return;
                }
            }
            sendFields("setup-race", "name", name.getText().toString().trim(), "format", format.getSelectedItem(),
                "minutes", duration, "laps", target, "drivers", drivers.getText().toString(),
                "start", date, "phase_key", phaseKey, "lap_sets", plan);
            dialog.dismiss();
        } catch (NumberFormatException invalid) {
            laps.setError("Enter 1 to 999 laps.");
        }
    }

    private static int raceNumber(String input) {
        int value = Integer.parseInt(input.trim());
        if (value < 1 || value > 999) throw new NumberFormatException();
        return value;
    }

    private void editGrandPrixLaps() {
        if (state == null || state.optInt("set_number") == 0 || !state.optString("status").equals("Ready")) return;
        String phaseKey = state.optString("phase_key");
        int scheduled = state.optInt("scheduled_laps", state.optInt("lap_target"));
        LinearLayout form = column();
        form.setPadding(dp(18), dp(6), dp(18), dp(8));
        EditText amount = textField(form, "Laps (1–999)", Integer.toString(state.optInt("lap_target")),
                                    android.text.InputType.TYPE_CLASS_NUMBER);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle(state.optString("phase") + " laps").setView(form)
            .setPositiveButton("Apply", null).setNeutralButton("Use " + scheduled, (d, which) ->
                sendFields("set-laps:" + scheduled, "phase_key", phaseKey))
            .setNegativeButton("Cancel", null).create();
        dialog.setOnShowListener(v -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            try {
                sendFields("set-laps:" + raceNumber(amount.getText().toString()), "phase_key", phaseKey);
                dialog.dismiss();
            } catch (NumberFormatException invalid) {
                amount.setError("Enter 1 to 999 laps.");
            }
        }));
        dialog.show();
    }

    private void chooseLapKarts() {
        JSONObject race = state == null ? null : state.optJSONObject("lap_race");
        JSONArray options = race == null ? null : race.optJSONArray("options");
        if (options == null || options.length() == 0) {
            feedback.setText("No available karts. Check the fleet and current group assignments.");
            return;
        }
        String phaseKey = state.optString("phase_key");
        JSONArray entered = state.optJSONArray("race_karts");
        if (entered == null) entered = state.optJSONArray("lap_karts");
        String[] labels = new String[options.length()];
        boolean[] selected = new boolean[options.length()];
        for (int i = 0; i < labels.length; i++) {
            JSONObject kart = options.optJSONObject(i);
            labels[i] = kart.optString("label");
            if (entered != null) {
                for (int j = 0; j < entered.length(); j++) {
                    if (entered.optString(j).equals(kart.optString("id"))) selected[i] = true;
                }
            }
        }
        new AlertDialog.Builder(this).setTitle("Race Karts")
            .setMultiChoiceItems(labels, selected, (dialog, index, checked) -> selected[index] = checked)
            .setPositiveButton("Save Race Karts", (dialog, which) -> {
                JSONArray ids = new JSONArray();
                for (int i = 0; i < labels.length; i++) if (selected[i]) ids.put(options.optJSONObject(i).optString("id"));
                sendFields("lap-karts", "kart_ids", ids, "phase_key", phaseKey);
            }).setNegativeButton("Cancel", null).show();
    }

    private void sendFields(String command, Object... fields) {
        try {
            JSONObject action = new JSONObject().put("command", command);
            for (int i = 0; i < fields.length; i += 2) action.put((String)fields[i], fields[i + 1]);
            submitAction(action);
        } catch (org.json.JSONException invalid) {
            feedback.setText("Could not prepare this request.");
        }
    }

    private void confirmReset() {
        if (state == null) return;
        String phaseKey = state.optString("phase_key");
        new AlertDialog.Builder(this).setTitle("Reset Clock")
            .setMessage("Save the current results and reset this phase?")
            .setPositiveButton("Reset Clock", (dialog, which) -> {
                if (state != null && phaseKey.equals(state.optString("phase_key"))) sendCommand("reset");
                else feedback.setText("The race phase changed. Check the clock before resetting.");
            }).setNegativeButton("Cancel", null).show();
    }

    private void buildClockEditor(LinearLayout clock) {
        clockReadout = new LinearLayout(this);
        clockReadout.setGravity(Gravity.TOP | Gravity.CENTER_HORIZONTAL);
        int available = getResources().getConfiguration().screenWidthDp - 72;
        LinearLayout.LayoutParams readout = new LinearLayout.LayoutParams(dp(Math.min(330, available)), -2);
        readout.gravity = Gravity.CENTER_HORIZONTAL;
        clock.addView(clockReadout, readout);
        for (int i = 0; i < clockDigits.length; i++) {
            if (i == 3) {
                TextView separator = new TextView(this);
                clockSeparator = separator;
                separator.setGravity(Gravity.CENTER);
                separator.setText(":");
                separator.setTextSize(40);
                separator.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
                separator.setTextColor(AMBER);
                LinearLayout.LayoutParams space = new LinearLayout.LayoutParams(dp(22), dp(58));
                clockReadout.addView(separator, space);
            }
            LinearLayout digit = column();
            clockReadout.addView(digit, new LinearLayout.LayoutParams(0, -2, 1));
            TextView value = new TextView(this);
            clockDigits[i] = value;
            value.setTextSize(40);
            value.setTextColor(AMBER);
            value.setGravity(Gravity.CENTER);
            value.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
            digit.addView(value, new LinearLayout.LayoutParams(-1, dp(58)));
        }
        // Balance the optional hundreds-of-minutes column so the colon stays centred.
        clockReadout.addView(new android.view.View(this), new LinearLayout.LayoutParams(0, 1, 1));
        clock.addView(clockLock, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        clockEditActions = column();
        clock.addView(clockEditActions);
    }

    private boolean canEditClock() {
        if (state == null || !state.optBoolean("clock_edit_supported") || state.optInt("lap_target") != 0) return false;
        String status = state.optString("status");
        return status.equals("Ready") || status.equals("Running") || status.equals("Paused")
            || (status.equals("Finished") && state.has("clock_edit_seconds"));
    }

    private void toggleClockLock() {
        if (clockEditPhase != null) {
            lockClock();
        } else if (canEditClock()) {
            clockEditPhase = state.optString("phase_key");
            clockEditActions.removeAllViews();
            int[] options = durationOptions();
            Spinner choices = durationPicker(clockEditActions, 0, options);
            choices.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item,
                clockPresetLabels(options)));
            choices.setSelection(0);
            choices.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
                @Override public void onItemSelected(AdapterView<?> parent, android.view.View item, int index, long id) {
                    if (index == 0 || clockEditPhase == null) return;
                    if (canEditClock() && clockEditPhase.equals(state.optString("phase_key"))) {
                        String status = state.optString("status");
                        String command = status.equals("Running") || status.equals("Paused") ? "allotted:" : "clock:";
                        sendFields(command + options[index - 1] * 60, "phase_key", clockEditPhase);
                    }
                    lockClock();
                }
                @Override public void onNothingSelected(AdapterView<?> parent) { }
            });
            clockLock.setText("Lock Clock");
            paintClockReadout();
        }
    }

    private String[] clockPresetLabels(int[] options) {
        String[] labels = new String[options.length + 1];
        labels[0] = "Choose total duration";
        for (int i = 0; i < options.length; i++) labels[i + 1] = options[i] + " minutes";
        return labels;
    }

    private void lockClock() {
        clockEditPhase = null;
        clockLock.setText("Unlock Clock");
        paintClockReadout();
    }

    private void paintClockReadout() {
        boolean editing = clockEditPhase != null && state != null;
        clockEditActions.setVisibility(editing ? android.view.View.VISIBLE : android.view.View.GONE);
        paintTrackClock(SystemClock.elapsedRealtime());
    }

    private void paintTrackClock(long now) {
        if (state == null || lastHostTimer == null) return;
        paintManualClock(now);
        JSONObject track = state.optJSONObject("track_status");
        String text = synchronizedClock || track == null || lastHostTimer.showsLeader()
            ? lastHostTimer.text(now) : track.optString("display_clock");
        long elapsed = flashElapsed + Math.max(0, now - clockCapturedAt);
        if (flashStep > 0 && elapsed < flashDuration) text = elapsed / flashStep % 2 == 0 ? flashText : "";

        boolean digitsVisible = text.isEmpty() || text.indexOf(':') >= 0;
        clockReadout.setVisibility(digitsVisible ? android.view.View.VISIBLE : android.view.View.GONE);
        timer.setVisibility(digitsVisible ? android.view.View.GONE : android.view.View.VISIBLE);
        if (!digitsVisible) {
            updateClockText(timer, text);
            return;
        }
        clockReadout.setContentDescription(text.isEmpty() ? null : "Track timer " + text);
        updateClockText(clockSeparator, text.isEmpty() ? "" : ":");
        String digits = text.replace(":", "");
        for (int i = 0; i < clockDigits.length; i++) {
            int digit = i - (clockDigits.length - digits.length());
            updateClockText(clockDigits[i], digit < 0 ? "" : digits.substring(digit, digit + 1));
        }
    }

    private void updateClockText(TextView view, String value) {
        if (!android.text.TextUtils.equals(view.getText(), value)) view.setText(value);
    }

    private void paintManualClock(long now) {
        boolean visible = lastHostTimer != null && manualHostTimer != null;
        manualClockReadout.setVisibility(visible ? android.view.View.VISIBLE : android.view.View.GONE);
        if (visible) updateClockText(manualClockReadout, "Manual clock  " + manualHostTimer.text(now));
    }

    private void showSettings() {
        LinearLayout panel = column();
        ScrollView scroll = new ScrollView(this);
        scroll.addView(panel);
        panel.setPadding(dp(20), dp(10), dp(20), dp(12));
        String address = pairing == null ? "No saved connection" : pairing.getHost() + ":" + pairing.getPort();
        addText(panel, address, 18, INK, true, 0);
        addText(panel, connection.getText().toString(), 15, MUTED, false, 4);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Settings").setView(scroll)
            .setNegativeButton("Done", null).create();
        Button scanQr = button("Scan pairing QR", AMBER);
        panel.addView(scanQr, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        scanQr.setOnClickListener(view -> { dialog.dismiss(); scan(); });
        Button connectIp = button("Connect by IP", INK);
        panel.addView(connectIp, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        connectIp.setOnClickListener(view -> { dialog.dismiss(); showIpPairing(); });
        Button walk = button("Walk the track", INK);
        panel.addView(walk, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        walk.setOnClickListener(view -> {
            dialog.dismiss();
            Intent intent = new Intent(this, TrackWalkActivity.class);
            if (pairing != null && !pairingRejected) intent.putExtra("pairing", pairing.toString());
            startActivity(intent);
        });
        Button retry = button("Retry connection", INK);
        panel.addView(retry, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        retry.setEnabled(pairing != null && !pairingRejected);
        retry.setOnClickListener(view -> {
            nextAttempt = 0;
            retryDelay = 1000;
            if (!busy) request(null);
            dialog.dismiss();
        });
        Button forget = button("Forget connection", INK);
        panel.addView(forget, new LinearLayout.LayoutParams(-1, dp(CONTROL_HEIGHT)));
        forget.setEnabled(pairing != null);
        forget.setOnClickListener(view -> {
            generation++;
            pairing = null;
            lastHostTimer = null;
            pairingRejected = false;
            state = null;
            queuedCommand = null;
            busy = false;
            sendingCommand = false;
            getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).edit().clear().apply();
            connection.setText("Race Control · Disconnected");
            connection.setTextColor(MUTED);
            feedback.setText("");
            paintControls();
            dialog.dismiss();
        });
        dialog.show();
    }

    private Network findTrackNetwork() {
        ConnectivityManager manager = getSystemService(ConnectivityManager.class);
        if (manager == null) return null;
        for (Network candidate : manager.getAllNetworks()) {
            NetworkCapabilities properties = manager.getNetworkCapabilities(candidate);
            if (properties != null && (properties.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                    || properties.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))) return candidate;
        }
        return null;
    }

    private void chooseTarget() {
        JSONArray targets = state == null ? null : state.optJSONArray("kart_targets");
        if (targets == null || targets.length() == 0) return;
        String[] names = new String[targets.length()];
        for (int i = 0; i < names.length; i++) names[i] = targets.optString(i);
        new AlertDialog.Builder(this).setTitle("Kart target").setItems(names,
            (dialog, index) -> sendCommand("target:" + names[index])).setNegativeButton("Cancel", null).show();
    }

    private void chooseBooking() {
        JSONArray bookings = state == null ? null : state.optJSONArray("bookings");
        if (bookings == null || bookings.length() == 0) return;
        String phaseKey = state.optString("phase_key");
        String[] starts = new String[bookings.length()];
        String[] labels = new String[bookings.length()];
        for (int i = 0; i < labels.length; i++) {
            JSONObject booking = bookings.optJSONObject(i);
            if (booking == null) return;
            starts[i] = booking.optString("start");
            labels[i] = starts[i] + "\n" + booking.optString("name") + " · " + booking.optString("format");
        }
        new AlertDialog.Builder(this).setTitle("Load scheduled race").setItems(labels, (dialog, index) -> {
            if (state != null && phaseKey.equals(state.optString("phase_key"))) {
                sendCommand("booking:" + starts[index]);
            } else {
                feedback.setText("The race phase changed. Open the schedule again.");
            }
        }).setNegativeButton("Cancel", null).show();
    }

    private void scan() {
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startActivityForResult(new Intent(this, ScanActivity.class), 2);
        } else {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, 1);
        }
    }

    private void scanDriver() {
        if (state == null) return;
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            driverScanPhase = state.optString("phase_key");
            scanTag("Scan the customer's driver QR", "indoorraceway-driver:IR-D-[A-F0-9]{10}", 4);
        } else {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, 3);
        }
    }

    private void showDriverScans() {
        if (state == null || !state.optBoolean("helmet_assignment_supported")) {
            scanDriver();
            return;
        }
        new AlertDialog.Builder(this).setTitle("Driver and Helmet QR")
            .setItems(new String[]{"Scan Helmet + Kart", "Scan Driver + Helmet + Kart", "Link Driver to Race"},
                (dialog, index) -> {
                    if (index == 2) scanDriver();
                    else {
                        includeDriverQr = index == 1;
                        beginHelmetScans();
                    }
                }).setNegativeButton("Cancel", null).show();
    }

    private void scanTag(String prompt, String pattern, int request) {
        startActivityForResult(new Intent(this, ScanActivity.class)
            .putExtra("prompt", prompt).putExtra("pattern", pattern), request);
    }

    private void beginHelmetScans() {
        if (state == null) return;
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, 5);
            return;
        }
        helmetPhase = state.optString("phase_key");
        scannedHelmet = null;
        scannedDriver = "";
        if (includeDriverQr) scanTag("Scan the customer's driver QR", "indoorraceway-driver:IR-D-[A-F0-9]{10}", 7);
        else scanHelmetTag();
    }

    private void scanHelmetTag() {
        scanTag("Scan the helmet QR", "http://[^/]+/register/[A-Za-z0-9_-]{32}/helmet/[0-9a-f]{32}", 5);
    }

    @Override public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(request, permissions, results);
        if (request == 1 && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) scan();
        else if (request == 1) feedback.setText("Allow camera access to scan the pairing QR.");
        else if (request == 3 && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) scanDriver();
        else if (request == 3) feedback.setText("Allow camera access to scan a driver QR.");
        else if (request == 5 && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) beginHelmetScans();
        else if (request == 5) feedback.setText("Allow camera access to scan the helmet and kart.");
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == 5 || request == 6 || request == 7) {
            if (result != RESULT_OK || data == null) return;
            String value = data.getStringExtra("pairing");
            if (request == 7) {
                scannedDriver = value;
                scanHelmetTag();
            } else if (request == 5) {
                scannedHelmet = value;
                scanTag("Scan the kart QR", "indoorraceway-kart:[0-9a-f]{32}", 6);
            } else if (scannedHelmet != null && state != null && state.optString("phase_key").equals(helmetPhase)) {
                try {
                    submitAction(new JSONObject().put("command", "assign-helmet").put("phase_key", helmetPhase)
                        .put("helmet_qr", scannedHelmet).put("kart_qr", value).put("driver_qr", scannedDriver));
                } catch (org.json.JSONException invalid) {
                    feedback.setText("Could not prepare the helmet assignment.");
                }
            } else {
                feedback.setText("The race changed. Scan the helmet and kart again.");
            }
            return;
        }
        if (request == 4 && result == RESULT_OK && data != null) {
            String qr = data.getStringExtra("pairing");
            if (qr == null || !qr.matches("indoorraceway-driver:IR-D-[A-F0-9]{10}")) {
                feedback.setText("Scan an Indoor Raceway driver QR.");
            } else if (state != null && state.optString("phase_key").equals(driverScanPhase)) {
                try {
                    submitAction(new JSONObject().put("command", "link-driver")
                        .put("phase_key", driverScanPhase).put("driver_qr", qr));
                } catch (org.json.JSONException invalid) {
                    feedback.setText("Could not prepare the driver profile.");
                }
            } else {
                feedback.setText("The race changed. Check the current race and scan again.");
            }
            driverScanPhase = null;
            return;
        }
        if (request != 2 || result != RESULT_OK || data == null) return;
        try {
            connectToTiming(validatedPairing(data.getStringExtra("pairing")));
        } catch (IllegalArgumentException | NullPointerException invalid) {
            feedback.setText("Scan the pairing QR from Indoor Raceway Race Control.");
        }
    }

    private void showIpPairing() {
        LinearLayout form = column();
        form.setPadding(dp(20), dp(6), dp(20), dp(10));
        int input = android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS;
        EditText address = textField(form, "Timing PC IP and port", "", input);
        EditText key = textField(form, "Pairing key or link", "", input | android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD);
        addText(form, "Use the pairing key from the timing PC. For USB testing, use 127.0.0.1 and the same port.",
                15, MUTED, false, 8);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Connect by IP").setView(form)
            .setNegativeButton("Cancel", null).setPositiveButton("Connect", null).create();
        dialog.setOnShowListener(v -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            try {
                String endpoint = address.getText().toString().trim();
                String token = key.getText().toString().trim();
                if (!endpoint.contains(":")) endpoint += ":51935";
                connectToTiming(validatedPairing(token.startsWith("porirua://") ? token
                    : "porirua://" + endpoint + "/pair#" + token));
                dialog.dismiss();
            } catch (IllegalArgumentException invalid) {
                address.setError("Enter a local IPv4 address, port and valid pairing key.");
            }
        }));
        dialog.show();
    }

    private void connectToTiming(URI code) {
        generation++;
        pairing = code;
        lastHostTimer = null;
        manualHostTimer = null;
        pairingRejected = false;
        retryDelay = 1000;
        nextAttempt = 0;
        state = null;
        busy = false;
        sendingCommand = false;
        queuedCommand = null;
        getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).edit().putString("endpoint", code.toString())
            .remove("rejected").apply();
        connection.setText("Race Control · Connecting");
        connection.setTextColor(AMBER);
        feedback.setText("");
        paintControls();
    }

    private URI validatedPairing(String value) {
            URI code = URI.create(value);
            String host = code.getHost();
            if (!"porirua".equals(code.getScheme()) || !"/pair".equals(code.getPath()) ||
                code.getPort() < 1 || code.getPort() > 65535 || code.getRawUserInfo() != null ||
                host == null || !host.matches("(\\d{1,3}\\.){3}\\d{1,3}") ||
                code.getRawFragment() == null || !code.getRawFragment().matches("[A-Za-z0-9_-]{43}")) {
                throw new IllegalArgumentException();
            }
            String[] parts = host.split("\\.");
            int first = Integer.parseInt(parts[0]), second = Integer.parseInt(parts[1]);
            for (String part : parts) {
                if (Integer.parseInt(part) > 255 || (part.length() > 1 && part.startsWith("0"))) {
                    throw new IllegalArgumentException();
                }
            }
            if (!"127.0.0.1".equals(host) &&
                !(first == 10 || first == 192 && second == 168 || first == 172 && second >= 16 && second <= 31)) {
                throw new IllegalArgumentException();
            }
            String route = "127.0.0.1".equals(host) ? "usb" : "lan";
            if (code.getRawQuery() != null && !code.getRawQuery().matches("v=1&role=(helper|operator)&via=" + route)) {
                throw new IllegalArgumentException();
            }
            return code;
    }

    private void request(JSONObject command) {
        URI endpoint = pairing;
        boolean usb = "127.0.0.1".equals(endpoint.getHost());
        Network trackNetwork = usb ? null : findTrackNetwork();
        if (!usb && trackNetwork == null) {
            state = null;
            queuedCommand = null;
            connection.setText("Race Control · Wi-Fi disconnected");
            connection.setTextColor(AMBER);
            feedback.setText("Connect this phone to the track Wi-Fi.");
            nextAttempt = SystemClock.elapsedRealtime() + 1000;
            paintControls();
            return;
        }
        long version = generation;
        busy = true;
        sendingCommand = command != null;
        if (command != null) paintControls();
        network.execute(() -> {
            JSONObject response = null;
            long requestStarted = SystemClock.elapsedRealtime();
            String error = null;
            int code = 0;
            HttpURLConnection client = null;
            try {
                URL url = new URL("http", endpoint.getHost(), endpoint.getPort(), command == null ? "/state" : "/control");
                client = (HttpURLConnection) (usb ? url.openConnection(java.net.Proxy.NO_PROXY)
                    : trackNetwork.openConnection(url, java.net.Proxy.NO_PROXY));
                client.setConnectTimeout(1800);
                client.setReadTimeout(1800);
                client.setInstanceFollowRedirects(false);
                client.setRequestProperty("Authorization", "Bearer " + endpoint.getRawFragment());
                if (command != null) {
                    client.setRequestMethod("POST");
                    client.setDoOutput(true);
                    client.setRequestProperty("Content-Type", "application/json");
                    byte[] body = command.toString().getBytes(StandardCharsets.UTF_8);
                    client.setFixedLengthStreamingMode(body.length);
                    try (java.io.OutputStream stream = client.getOutputStream()) {
                        stream.write(body);
                    }
                }
                code = client.getResponseCode();
                try (InputStream stream = code == 200 ? client.getInputStream() : client.getErrorStream()) {
                    ByteArrayOutputStream output = new ByteArrayOutputStream();
                    byte[] chunk = new byte[1024];
                    int count;
                    while (stream != null && (count = stream.read(chunk)) != -1) {
                        if (output.size() + count > 131072) throw new java.io.IOException("Response too large");
                        output.write(chunk, 0, count);
                    }
                    JSONObject payload = new JSONObject(output.toString("UTF-8"));
                    if (code == 200) response = payload;
                    else error = payload.optString("error", "Control request failed.");
                }
            } catch (Exception unavailable) {
                error = "Cannot reach the timing PC at " + endpoint.getHost() + ":" + endpoint.getPort() + ".";
            } finally {
                if (client != null) client.disconnect();
            }
            JSONObject received = response;
            long responseAt = SystemClock.elapsedRealtime();
            String message = error;
            int status = code;
            ui.post(() -> {
                if (version != generation || isDestroyed()) return;
                busy = false;
                sendingCommand = false;
                if (received != null) {
                    state = received;
                    lastReply = SystemClock.elapsedRealtime();
                    rememberHostTimer(received, responseAt,
                        command == null ? Math.min(250, (responseAt - requestStarted) / 2) : 0);
                    retryDelay = 1000;
                    nextAttempt = 0;
                    connection.setText(received.optString("role").equals("helper") ?
                        "Track helper · Connected" : "Race Control · Connected");
                    connection.setTextColor(0xff8defb0);
                    if (command != null) {
                        feedback.setText(received.optString("assignment_notice", "Accepted by timing PC"));
                        if (command.optString("command").startsWith("clock:")) lockClock();
                    }
                    else if (feedback.getText().toString().startsWith("Cannot reach") ||
                             feedback.getText().toString().startsWith("Connect this phone")) feedback.setText("");
                } else if ((status != 409 && status != 403) || state == null) {
                    state = null;
                    connection.setText(status == 401 ? "Race Control · Pair again" : "Race Control · Reconnecting");
                    connection.setTextColor(AMBER);
                    if (status == 401) {
                        lastHostTimer = null;
                        pairingRejected = true;
                        getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).edit().putBoolean("rejected", true).apply();
                    } else if (status != 409 && status != 403) {
                        nextAttempt = SystemClock.elapsedRealtime() + retryDelay;
                        retryDelay = Math.min(retryDelay * 2, 8000);
                    }
                }
                JSONObject pending = queuedCommand;
                queuedCommand = null;
                if (message != null) {
                    feedback.setText(command != null && status == 0
                        ? "Command result unknown. Check the live state before retrying." : message);
                } else if (received != null && pending != null && hasWindowFocus()) {
                    request(pending);
                }
                paintControls();
                JSONObject result = received == null ? null : received.optJSONObject("result_detail");
                if (result != null && hasWindowFocus()) showResult(result, received.optBoolean("print_colour", true));
            });
        });
    }

    private void paintControls() {
        clockLock.setEnabled(false);
        groupsButton.setEnabled(false);
        kartsButton.setEnabled(false);
        driversButton.setEnabled(false);
        setupButton.setEnabled(false);
        resultsButton.setEnabled(false);
        assignButton.setEnabled(false);
        lapKartsButton.setEnabled(false);
        targetButton.setEnabled(false);
        bookingsButton.setEnabled(false);
        editSetButton.setVisibility(android.view.View.GONE);
        for (Button button : buttons.values()) {
            button.setEnabled(false);
            button.setSelected(false);
            button.setAlpha(0.45f);
        }
        if (state == null) {
            lockClock();
            targetButton.setText("Kart target");
            paintOfflineTimer();
            trackStatus.setText("Waiting for live timing.");
            renderLiveTiming(null);
            return;
        }
        showRole(state.optString("role").equals("helper"));
        JSONObject layout = state.optJSONObject("app_layout");
        JSONArray navigation = layout == null ? null : layout.optJSONArray("navigation");
        renderNavigation(navigation);
        JSONArray sections = layout == null ? null : layout.optJSONArray("sections");
        renderSections(sections);
        rememberLayout("navigation", navigation);
        rememberLayout("sections", sections);
        int target = state.optInt("lap_target");
        int currentSet = state.optInt("set_number");
        String step = currentSet > 0 ? (state.optBoolean("set_final") ? " · Final" :
            " · Set " + currentSet + " of " + state.optInt("set_count"))
            : target > 0 ? " · Leg " + state.optInt("leg", 1) : "";
        session.setText(state.optString("name") + step);
        String status = state.optString("status");
        groupsButton.setEnabled(state.has("grouping") && !sendingCommand && queuedCommand == null);
        kartsButton.setEnabled(state.has("fleet") && !sendingCommand && queuedCommand == null);
        driversButton.setEnabled(state.optBoolean("driver_link_supported") && !sendingCommand &&
            queuedCommand == null && !status.equals("Finished"));
        boolean idle = !sendingCommand && queuedCommand == null;
        JSONObject roster = state.optJSONObject("race_drivers");
        JSONArray assignable = roster == null ? null : roster.optJSONArray("live");
        setupButton.setEnabled(idle && roster != null);
        resultsButton.setEnabled(idle && state.has("results"));
        assignButton.setEnabled(idle && assignable != null && assignable.length() > 0);
        lapKartsButton.setEnabled(idle && state.has("lap_race") && status.equals("Ready"));
        JSONArray bookings = state.optJSONArray("bookings");
        bookingsButton.setEnabled(!sendingCommand && queuedCommand == null &&
            (status.equals("Ready") || status.equals("Finished")) && bookings != null && bookings.length() > 0);
        boolean held = state.optBoolean("clock_held");
        phase.setText(state.optString("format") + " / " + state.optString("phase") + " (" +
            state.optInt("phase_index", 1) + "/" + state.optInt("phase_count", 1) + ") · " +
            (status.equals("Ready") ? (held ? "Clock held" : "Starts on first crossing") : status));
        int seconds = state.optInt("seconds");
        JSONArray entered = state.optJSONArray("lap_karts");
        int competitors = entered == null ? 0 : entered.length();
        if (target > 0 && state.has("lap_completed")) {
            phase.setText(competitors == 0 ? "Choose the lap race karts" :
                state.optInt("lap_completed") + "/" + competitors + " karts at zero · " + status);
        }
        boolean hasTime = target > 0 ? competitors > 0 || !state.has("lap_karts") : seconds > 0;
        buttons.get("start").setText(status.equals("Paused") ? "Resume" : "Start");
        buttons.get("pause").setText(status.equals("Ready") ? (held ? "Arm First Pass" : "Hold Clock") : "Stop");
        paint("start", (status.equals("Ready") || status.equals("Paused")) && hasTime, false);
        paint("pause", status.equals("Running") || (status.equals("Ready") && (hasTime || !held)), false);
        paint("finish", status.equals("Running") || status.equals("Paused"), false);
        buttons.get("next").setText(state.optString("next_label", target > 0 ? "Next Leg" : "Next phase"));
        paint("next", state.optBoolean("can_advance",
            status.equals("Finished") && (target > 0 || state.optInt("phase_index") < state.optInt("phase_count"))), false);
        if (currentSet > 0 && status.equals("Ready")) {
            editSetButton.setVisibility(android.view.View.VISIBLE);
            editSetButton.setEnabled(idle);
        }
        paint("hold", status.equals("Running") || status.equals("Paused"), false);
        paint("reset", true, false);
        boolean editable = canEditClock();
        if (clockEditPhase != null) {
            if (!editable || !clockEditPhase.equals(state.optString("phase_key"))) lockClock();
        }
        paintClockReadout();
        clockLock.setEnabled(editable && !sendingCommand && queuedCommand == null);
        if (clockEditPhase == null) {
            clockLock.setText(state.optBoolean("clock_edit_supported") ? "Unlock Clock" : "Restart PC to edit clock");
        }
        for (String signal : new String[]{"green", "yellow", "red"}) {
            paint(signal, true, signal.equalsIgnoreCase(state.optString("signal")));
        }
        targetButton.setText(state.optString("kart_target", "All karts"));
        targetButton.setEnabled(!sendingCommand && queuedCommand == null);
        String setting = state.optString("speed_setting", "normal");
        for (String speed : new String[]{"normal", "stop-karts", "speed1", "speed2", "speed3", "speed4"}) {
            paint(speed, true, speed.equals(setting));
        }
        JSONObject presets = state.optJSONObject("speed_presets");
        if (presets != null) {
            for (int i = 1; i <= 4; i++) {
                String key = "speed" + i;
                if (presets.has(key)) buttons.get(key).setText(presets.optString(key));
            }
        }
        if (clockEditPhase == null) {
            JSONObject track = state.optJSONObject("track_status");
            if (track != null) {
                if (!track.optString("display_phase").equals(state.optString("phase"))) {
                    phase.setText(track.optString("display_phase"));
                }
            }
        }
        showTrackStatus();
        paintSynchronizedTimers();
    }

    private void rememberLayout(String property, JSONArray layout) {
        if (layout == null) return;
        String value = layout.toString();
        if (!value.equals(getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).getString(property, ""))) {
            getSharedPreferences(PAIRING_STORE, MODE_PRIVATE).edit().putString(property, value).apply();
        }
    }

    private void rememberHostTimer(JSONObject snapshot, long responseAt, long transit) {
        JSONObject track = snapshot.optJSONObject("track_status");
        JSONObject reading = track == null ? null : track.optJSONObject("display_timer");
        synchronizedClock = reading != null && track.has("sample_age_ms");
        clockCapturedAt = responseAt - (synchronizedClock ? Math.max(0, track.optLong("sample_age_ms")) + transit : 0);
        flashElapsed = synchronizedClock ? track.optInt("flash_elapsed_ms") : 0;
        flashDuration = synchronizedClock ? track.optInt("flash_duration_ms") : 0;
        flashStep = synchronizedClock ? track.optInt("flash_step_ms") : 0;
        flashText = synchronizedClock ? track.optString("flash_text", "00:00") : "00:00";
        if (synchronizedClock && track.has("flash_leader_laps")) {
            flashText = OfflineTimer.leaderText(track.optString("flash_leader_kart"));
        }
        JSONObject manual = track == null ? null : track.optJSONObject("manual_timer");
        manualHostTimer = manual == null ? null : new OfflineTimer(manual.optString("phase"),
            manual.optLong("remaining_ms"), manual.optBoolean("advancing"), clockCapturedAt);
        if (reading != null) {
            lastHostTimer = new OfflineTimer(reading.optString("phase"), reading.optLong("remaining_ms"),
                reading.optBoolean("advancing"), clockCapturedAt,
                "laps".equals(reading.optString("mode")), reading.optString("lap_leader"));
            return;
        }
        // Older hosts still supply the shared race clock in the main state.
        String status = snapshot.optString("status");
        boolean laps = snapshot.optInt("lap_target") > 0;
        boolean starting = !snapshot.isNull("start_seconds");
        int seconds = status.equals("Finished") ? 0 : starting ? snapshot.optInt("start_seconds") : snapshot.optInt("seconds");
        lastHostTimer = new OfflineTimer(snapshot.optString("phase"), seconds * 1000L,
            starting || status.equals("Running"), clockCapturedAt, laps && !starting, "");
    }

    private void paintSynchronizedTimers() {
        if (!synchronizedClock || lastHostTimer == null) return;
        long now = SystemClock.elapsedRealtime();
        paintTrackClock(now);
        for (Map.Entry<TextView, OfflineTimer> row : liveTimers.entrySet()) {
            updateClockText(row.getKey(), row.getValue().text(now));
        }
    }

    private void paintOfflineTimer() {
        clockReadout.setVisibility(android.view.View.GONE);
        timer.setVisibility(android.view.View.VISIBLE);
        paintManualClock(SystemClock.elapsedRealtime());
        if (lastHostTimer == null) {
            session.setText("No live session");
            phase.setText("");
            timer.setText("--:--");
            return;
        }
        session.setText(lastHostTimer.phase);
        phase.setText(lastHostTimer.advancing ? "Offline estimate · reconnecting" : "Last host reading · offline");
        timer.setText(lastHostTimer.text(SystemClock.elapsedRealtime()));
    }

    private void showRole(boolean helper) {
        if (helperMode == helper) return;
        helperMode = helper;
        int visibility = helper ? android.view.View.GONE : android.view.View.VISIBLE;
        kartsButton.setVisibility(visibility);
        resultsButton.setVisibility(visibility);
        lockClock();
        clockLock.setVisibility(helper ? android.view.View.GONE : android.view.View.VISIBLE);
        trackStatusPanel.setVisibility(helper ? android.view.View.VISIBLE : android.view.View.GONE);
        controls.setVisibility(helper ? android.view.View.GONE : android.view.View.VISIBLE);
        paintNavigationLabels();
    }

    private void showTrackStatus() {
        StringBuilder text = new StringBuilder();
        JSONObject track = state.optJSONObject("track_status");
        text.append("Signal  ").append(state.optString("signal")).append("\n");
        if (track != null) {
            text.append(track.optString("display_phase")).append("\n");
            JSONObject reading = track.optJSONObject("display_timer");
            String leader = track.optString("flash_leader_kart", reading == null ? "" : reading.optString("lap_leader"));
            if (!leader.isEmpty()) text.append("Leader  ").append(leader).append("\n");
            text.append(track.optString("decoder")).append("\n");
            if (track.optBoolean("standby")) text.append("Standby timing host active\n");
        }
        JSONArray live = state.optJSONArray("live_timing");
        JSONObject lapRace = live == null ? state.optJSONObject("lap_race") : null;
        JSONArray entrants = lapRace == null ? null : lapRace.optJSONArray("entrants");
        if (entrants != null && entrants.length() > 0) {
            for (int i = 0; i < entrants.length(); i++) {
                JSONObject kart = entrants.optJSONObject(i);
                if (kart != null) text.append("\n").append(kart.optString("group", "Main race")).append(" · ")
                    .append(kart.optString("kart")).append(" · ")
                    .append(kart.optInt("remaining")).append(" laps left");
            }
        }
        JSONObject grouping = live == null ? state.optJSONObject("grouping") : null;
        if (grouping != null) {
            for (String key : new String[]{"groups", "individuals"}) {
                JSONArray timers = grouping.optJSONArray(key);
                if (timers == null) continue;
                for (int i = 0; i < timers.length(); i++) {
                    JSONObject timer = timers.optJSONObject(i);
                    if (timer != null) text.append("\n").append(timer.optString("name"))
                        .append("  ·  ").append(timer.optString("remaining"));
                }
            }
        }
        trackStatus.setText(text.toString().trim());
        renderLiveTiming(live);
    }

    private boolean draggingLiveKart;

    private void renderLiveTiming(JSONArray groups) {
        if (groups == null) draggingLiveKart = false;
        if (draggingLiveKart) return;
        String current = groups == null ? "" : groups.toString();
        if (current.equals(lastLiveTiming)) return;
        lastLiveTiming = current;
        liveTimers.clear();
        liveTiming.removeAllViews();
        if (groups == null) return;
        if (groups.length() == 0) {
            addText(liveTiming, "No karts on track.", 16, MUTED, false, 8);
            return;
        }
        JSONObject first = groups.optJSONObject(0);
        if (first != null && first.has("drop_group")) {
            TextView individuals = addText(liveTiming, "Individual Karts · Drop here", 16, AMBER, true, 8);
            individuals.setMinHeight(dp(48));
            individuals.setGravity(Gravity.CENTER_VERTICAL);
            bindKartDrop(individuals, "individual", "", "");
        }
        for (int index = 0; index < groups.length(); index++) {
            JSONObject group = groups.optJSONObject(index);
            if (group == null) continue;
            LinearLayout card = column();
            card.setPadding(dp(12), dp(6), dp(12), dp(6));
            card.setBackground(box(SURFACE, 8));
            LinearLayout.LayoutParams cardParams = new LinearLayout.LayoutParams(-1, -2);
            cardParams.topMargin = dp(8);
            liveTiming.addView(card, cardParams);
            LinearLayout header = new LinearLayout(this);
            header.setGravity(Gravity.CENTER_VERTICAL);
            card.addView(header, new LinearLayout.LayoutParams(-1, -2));
            TextView name = addText(header, group.optString("name"), 16, AMBER, true, 0);
            name.setLayoutParams(new LinearLayout.LayoutParams(0, -2, 1));
            String destination = group.optString("drop_group");
            if (!destination.isEmpty()) bindKartDrop(name, destination, "", "");
            JSONObject raceRules = findGroupRules(group.optString("rules_id"));
            if (raceRules != null) {
                Button rules = button("Rules", AMBER);
                header.addView(rules, new LinearLayout.LayoutParams(-2, dp(48)));
                rules.setOnClickListener(v -> editGroupRules(raceRules));
                JSONArray plan = raceRules.optJSONArray("lap_plan");
                if (!raceRules.optBoolean("shared_rules") && plan != null && plan.length() > 0 && !destination.isEmpty()) {
                    Button recompute = button("Recompute Set", AMBER);
                    card.addView(recompute, new LinearLayout.LayoutParams(-1, dp(48)));
                    recompute.setOnClickListener(v -> new AlertDialog.Builder(this).setTitle("Recompute Current Set?")
                        .setPositiveButton("Recompute", (dialog, selected) -> sendFields("recompute-live-set", "group", destination))
                        .setNegativeButton("Cancel", null).show());
                }
            }
            if (group.has("set_time")) {
                TextView allotted = addText(header, "Set " + group.optString("set_time"), 14, MUTED, false, 0);
                allotted.setPadding(dp(6), 0, dp(8), 0);
            }
            if (group.has("roster_id")) {
                JSONObject grouping = state.optJSONObject("grouping");
                JSONArray settings = grouping == null ? null : grouping.optJSONArray("groups");
                if (settings != null) for (int i = 0; i < settings.length(); i++) {
                    JSONObject match = settings.optJSONObject(i);
                    if (match != null && group.optString("roster_id").equals(match.optString("roster_id"))) {
                        addKartRosterButtons(card, match, null);
                        break;
                    }
                }
            }
            String setStatus = group.optString("set_status");
            if (!setStatus.isEmpty()) addText(card, setStatus, 16, AMBER, true, 3);
            boolean sharedTime = group.has("remaining");
            if (sharedTime) {
                TextView groupTimer = addText(header, group.optString("remaining"), 17, AMBER, true, 0);
                bindLiveTimer(groupTimer, group);
            }
            JSONObject groupClock = group.optJSONObject("time_control");
            if (groupClock != null) {
                Button edit = button("Edit Group Time", AMBER);
                card.addView(edit, new LinearLayout.LayoutParams(-1, dp(48)));
                edit.setOnClickListener(view -> editLiveDuration(groupClock, group.optString("name")));
            }
            JSONArray karts = group.optJSONArray("karts");
            if (karts == null) continue;
            for (int row = 0; row < karts.length(); row++) {
                JSONObject kart = karts.optJSONObject(row);
                if (kart == null) continue;
                LinearLayout line = new LinearLayout(this);
                line.setGravity(Gravity.CENTER_VERTICAL);
                line.setMinimumHeight(dp(36));
                card.addView(line, new LinearLayout.LayoutParams(-1, -2));
                TextView number = addText(line, kart.optString("kart"), 20, INK, true, 0);
                number.setLayoutParams(new LinearLayout.LayoutParams(0, -2, 1));
                String kartKey = kart.optString("key");
                if (!destination.isEmpty() && !kartKey.isEmpty()) {
                    bindKartDrop(line, destination, kartKey, kart.optString("kart"));
                    number.setOnLongClickListener(view -> {
                        if (state == null || sendingCommand) return false;
                        String[] payload = {kartKey, destination, kart.optString("kart"), state.optString("phase_key")};
                        draggingLiveKart = view.startDragAndDrop(null, new View.DragShadowBuilder(number), payload, 0);
                        return draggingLiveKart;
                    });
                    number.setOnClickListener(view -> liveKartActions(kartKey, kart.optString("kart")));
                }
                if (kart.has("laps")) {
                    int laps = kart.optInt("laps");
                    int target = kart.optInt("lap_target");
                    String countText = target > 0 ? kart.optInt("set_laps") + " set, " + laps + " total"
                        : laps + (laps == 1 ? " lap" : " laps");
                    TextView count = addText(line, countText, 16, MUTED, false, 0);
                    LinearLayout.LayoutParams countLayout = new LinearLayout.LayoutParams(-2, -2);
                    countLayout.setMargins(dp(6), 0, dp(12), 0);
                    count.setLayoutParams(countLayout);
                }
                if (!sharedTime) {
                    String remaining = kart.optString("remaining");
                    String status = kart.optString("lap_status");
                    if (status.isEmpty() && "0 laps left".equals(remaining)) status = "Set complete";
                    TextView left = addText(line, status.isEmpty() ? (remaining.isEmpty() ? "No timer" : remaining) : status,
                                            17, status.isEmpty() ? INK : AMBER, false, 0);
                    left.setLayoutParams(new LinearLayout.LayoutParams(-2, -2));
                    bindLiveTimer(left, kart);
                    JSONObject kartClock = kart.optJSONObject("time_control");
                    if (kartClock != null) {
                        Button edit = button("Edit Time", AMBER);
                        line.addView(edit, new LinearLayout.LayoutParams(-2, dp(48)));
                        edit.setOnClickListener(view -> editLiveDuration(kartClock, kart.optString("kart")));
                    }
                }
            }
        }
    }

    private void bindKartDrop(View view, String group, String target, String label) {
        view.setOnDragListener((dropView, event) -> {
            if (!(event.getLocalState() instanceof String[])) return false;
            String[] payload = (String[]) event.getLocalState();
            switch (event.getAction()) {
                case DragEvent.ACTION_DRAG_ENTERED:
                    dropView.setAlpha(0.65f);
                    break;
                case DragEvent.ACTION_DRAG_EXITED:
                    dropView.setAlpha(1f);
                    break;
                case DragEvent.ACTION_DRAG_ENDED:
                    dropView.setAlpha(1f);
                    draggingLiveKart = false;
                    break;
                case DragEvent.ACTION_DROP:
                    dropView.setAlpha(1f);
                    if (payload[0].equals(target)) return false;
                    if (target.isEmpty()) {
                        sendFields("live-drop", "key", payload[0], "group", group, "phase_key", payload[3]);
                    } else {
                        boolean canSwap = !"individual".equals(group) && !group.equals(payload[1]);
                        String[] choices = canSwap ? new String[]{"Add to Group", "Swap"} : new String[]{"Add to Group"};
                        new AlertDialog.Builder(this).setTitle(payload[2] + " → " + label)
                            .setItems(choices, (dialog, selected) -> sendFields("live-drop", "key", payload[0],
                                "group", group, "target", target, "swap", selected == 1, "phase_key", payload[3]))
                            .setNegativeButton("Cancel", null).show();
                    }
                    break;
                default:
                    break;
            }
            return true;
        });
    }

    private void liveKartActions(String key, String label) {
        if (state == null) return;
        String phase = state.optString("phase_key");
        new AlertDialog.Builder(this).setTitle(label)
            .setItems(new String[]{"Move to Individual Karts", "Finish Kart"}, (dialog, selected) -> {
                if (selected == 0) {
                    sendFields("live-drop", "key", key, "group", "individual", "phase_key", phase);
                } else {
                    new AlertDialog.Builder(this).setTitle("Finish " + label + "?")
                        .setPositiveButton("Finish", (confirm, button) -> sendFields("finish-live-kart", "key", key, "phase_key", phase))
                        .setNegativeButton("Cancel", null).show();
                }
            }).setNegativeButton("Cancel", null).show();
    }

    private void bindLiveTimer(TextView view, JSONObject item) {
        JSONObject clock = item.optJSONObject("timer");
        if (clock != null && clock.optBoolean("advancing")) {
            liveTimers.put(view, new OfflineTimer("", clock.optLong("remaining_ms"), true, clockCapturedAt));
        }
    }

    private void paint(String key, boolean enabled, boolean selected) {
        Button button = buttons.get(key);
        button.setEnabled(enabled && !sendingCommand && queuedCommand == null);
        button.setSelected(selected);
        button.setAlpha(enabled ? 1f : 0.45f);
        if (!key.equals("green") && !key.equals("yellow") && !key.equals("red")) {
            button.setBackgroundTintList(ColorStateList.valueOf(selected ? 0xff495c73 : SURFACE));
        }
    }

    @Override protected void onResume() {
        super.onResume();
        nextAttempt = 0;
        ui.post(poll);
        ui.post(clockTick);
    }

    @Override protected void onPause() {
        ui.removeCallbacks(poll);
        ui.removeCallbacks(clockTick);
        queuedCommand = null;
        lockClock();
        super.onPause();
    }

    @Override protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        network.shutdownNow();
        super.onDestroy();
    }
}
