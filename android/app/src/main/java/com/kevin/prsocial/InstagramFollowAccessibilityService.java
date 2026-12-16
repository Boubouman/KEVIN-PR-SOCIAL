package com.kevin.prsocial;

import android.accessibilityservice.AccessibilityService;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.util.Log;
import android.content.SharedPreferences;
import java.net.URI;
import java.util.Locale;

public class InstagramFollowAccessibilityService extends AccessibilityService {

    private static final String FIREFOX = "org.mozilla.firefox";

    private static final int UNKNOWN = 0;
    private static final int FOLLOW = 1;
    private static final int FOLLOWING = 2;




    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        Log.i("KPS_ACCESS_DIAG", "SERVICE_CONNECTED");
        getSharedPreferences("kps_access_diag", MODE_PRIVATE).edit()
                .putBoolean("service_connected", true)
                .putLong("service_time", System.currentTimeMillis()).apply();
    }

    private long lastEventTime = 0;

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || event.getPackageName() == null) return;

        if (!FIREFOX.contentEquals(event.getPackageName())) return;

        Log.i("KPS_ACCESS_DIAG",
                "EVENT_RECEIVED package=" + event.getPackageName()
                + " type=" + event.getEventType());

        long now = android.os.SystemClock.elapsedRealtime();
        if (now - lastEventTime < 250) return;
        lastEventTime = now;
        SharedPreferences prefs = getSharedPreferences("kps_access_diag", MODE_PRIVATE);
        prefs.edit().putLong("firefox_time", System.currentTimeMillis())
                .putString("firefox_package", FIREFOX).apply();

        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) {
            Log.w("KPS_ACCESS_DIAG", "ROOT_WINDOW_NULL");
            prefs.edit().putString("profile", "")
                    .putInt("button_state", UNKNOWN)
                    .putInt("follow_count", 0).putInt("following_count", 0)
                    .putLong("scan_time", 0).apply();
            return;
        }

        String currentUrl = "";
        int buttonState = UNKNOWN;
        int followCount = 0;
        int followingCount = 0;

        try {
            ScanResult result = scanTree(root);
            currentUrl = result.url;
            buttonState = result.buttonState;
            followCount = result.followCount;
            followingCount = result.followingCount;
        } finally {
            root.recycle();
        }

        String username = instagramUsername(currentUrl);
        prefs.edit().putString("profile", username == null ? "" : username)
                .putInt("button_state", buttonState)
                .putInt("follow_count", followCount)
                .putInt("following_count", followingCount)
                .putLong("scan_time", System.currentTimeMillis()).apply();
        Log.i("KPS_ACCESS_DIAG", "profile="
                + (username == null ? "unknown" : username)
                + " follow_buttons=" + followCount
                + " following_buttons=" + followingCount
                + " state=" + buttonState
                + " mode=DIAGNOSTIC_ONLY");
        // Aucun appel API et aucune vérification automatique.
    }

    private static class ScanResult {
        String url = "";
        int buttonState = UNKNOWN;
        int followCount = 0;
        int followingCount = 0;
    }

    private ScanResult scanTree(AccessibilityNodeInfo root) {
        ScanResult result = new ScanResult();
        scanNode(root, result, 0, new int[]{0});
        return result;
    }

    private void scanNode(
            AccessibilityNodeInfo node,
            ScanResult result,
            int depth,
            int[] count) {

        if (node == null || depth > 35 || count[0]++ > 500) return;

        String viewId = "";
        try {
            String id = node.getViewIdResourceName();
            if (id != null) viewId = id.toLowerCase(Locale.ROOT);
        } catch (Exception ignored) {}

        if (viewId.contains("url_view") || viewId.contains("url_bar")) {
            CharSequence text = node.getText();
            CharSequence description = node.getContentDescription();

            String candidate = text != null ? text.toString() : "";
            if (candidate.isEmpty() && description != null) {
                candidate = description.toString();
            }

            if (isInstagramUrl(candidate)) {
                result.url = candidate;
            }
        }

        CharSequence className = node.getClassName();
        boolean buttonLike = node.isClickable()
                || (className != null
                && className.toString().toLowerCase(Locale.ROOT)
                .contains("button"));

        if (buttonLike) {
            CharSequence text = node.getText();
            CharSequence description = node.getContentDescription();

            int state = classifyButton(text);
            if (state == UNKNOWN) state = classifyButton(description);

            if (state == FOLLOW) {
                result.followCount++;
                result.buttonState = FOLLOW;
            } else if (state == FOLLOWING) {
                result.followingCount++;
                result.buttonState = FOLLOWING;
            }
        }

        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) {
                scanNode(child, result, depth + 1, count);
                child.recycle();
            }
        }
    }

    private int classifyButton(CharSequence value) {
        if (value == null) return UNKNOWN;

        String text = value.toString().trim().toLowerCase(Locale.ROOT);

        if (text.equals("following")
                || text.equals("abonné")
                || text.equals("abonnée")
                || text.equals("abonné(e)")
                || text.equals("abonnée(e)")) {
            return FOLLOWING;
        }

        if (text.equals("follow") || text.equals("suivre")) {
            return FOLLOW;
        }

        return UNKNOWN;
    }

    private boolean isInstagramUrl(String value) {
        return instagramUsername(value) != null;
    }

    private String instagramUsername(String value) {
        try {
            String candidate = value.trim();
            if (!candidate.startsWith("http://")
                    && !candidate.startsWith("https://")) {
                candidate = "https://" + candidate;
            }

            URI uri = new URI(candidate);
            String host = uri.getHost();

            if (host == null) return null;
            host = host.toLowerCase(Locale.ROOT);

            if (!host.equals("instagram.com")
                    && !host.endsWith(".instagram.com")) {
                return null;
            }

            String path = uri.getPath();
            if (path == null) return null;

            String[] parts = path.split("/");
            for (String part : parts) {
                if (!part.isEmpty()) {
                    if (part.equalsIgnoreCase("p")
                            || part.equalsIgnoreCase("reel")
                            || part.equalsIgnoreCase("stories")
                            || part.equalsIgnoreCase("explore")) {
                        return null;
                    }
                    return part.toLowerCase(Locale.ROOT);
                }
            }
        } catch (Exception ignored) {}

        return null;
    }

    @Override
    public void onInterrupt() {
        Log.w("KPS_ACCESS_DIAG", "SERVICE_INTERRUPTED");
    }

    @Override
    public void onDestroy() {
        Log.w("KPS_ACCESS_DIAG", "SERVICE_DESTROYED");
        getSharedPreferences("kps_access_diag", MODE_PRIVATE).edit()
                .putBoolean("service_connected", false)
                .putLong("service_time", System.currentTimeMillis()).apply();
        super.onDestroy();
    }
}
