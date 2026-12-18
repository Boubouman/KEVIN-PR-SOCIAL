package com.kevin.prsocial;

import android.app.Activity;
import android.graphics.PixelFormat;
import android.graphics.Color;
import android.graphics.RectF;
import android.graphics.Paint;
import android.graphics.Canvas;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.provider.Settings;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Button;
import android.app.AlertDialog;
import android.os.Bundle;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.DialogInterface;
import android.net.Uri;
import android.webkit.WebView;
import android.webkit.WebSettings;
import android.webkit.WebViewClient;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.widget.EditText;
import android.text.InputType;
import android.util.Base64;
import android.widget.Toast;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import com.chaquo.python.PyObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.util.HashMap;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

public class MainActivity extends Activity {
    private WebView webView;
    private boolean retourInstagram = false;
    private boolean backendLance = false;

    private static final String PREFS = "kevin_pr_secure";
    private static final String TOKEN_KEY = "encrypted_api_token";
    private static final String KEY_ALIAS = "KevinPRSocialTokenKey";
    private static final String SERVER_URL = "http://127.0.0.1:5000/";
    private static volatile String localAuthToken;

    private static synchronized String obtenirJetonLocal() {
        if (localAuthToken == null) {
            byte[] bytes = new byte[32];
            new SecureRandom().nextBytes(bytes);
            localAuthToken = Base64.encodeToString(
                bytes, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING
            );
        }
        return localAuthToken;
    }

    private static void authentifierConnexionLocale(HttpURLConnection c) {
        c.setRequestProperty("Authorization", "Bearer " + obtenirJetonLocal());
    }

    private boolean verifierSanteAuthentifiee(HttpURLConnection c) throws Exception {
        if (c.getResponseCode() != 200) return false;
        java.io.BufferedReader reader = new java.io.BufferedReader(
            new java.io.InputStreamReader(c.getInputStream(), "UTF-8")
        );
        StringBuilder body = new StringBuilder();
        String line;
        while ((line = reader.readLine()) != null) body.append(line);
        reader.close();
        return new org.json.JSONObject(body.toString())
            .optBoolean("authenticated", false);
    }

    private void chargerInterfaceProtegee() {
        HashMap<String, String> headers = new HashMap<>();
        headers.put("Authorization", "Bearer " + obtenirJetonLocal());
        webView.loadUrl(SERVER_URL, headers);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        webView = new WebView(this);
        webView.addJavascriptInterface(this, "Android");
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);

        // Renforcement de la sécurité WebView
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            settings.setSafeBrowsingEnabled(true);
        }

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return gererNavigation(url);
            }

            @Override
            public boolean shouldOverrideUrlLoading(
                    WebView view, WebResourceRequest request) {
                return gererNavigation(request.getUrl().toString());
            }
        });

        setContentView(webView);

        String token = lireToken();
        if (token == null || token.isEmpty()) {
            demanderToken();
        } else {
            demarrerBackend(token);
        }
    }

    private boolean gererNavigation(String url) {
        Uri uri = Uri.parse(url);
        String scheme = uri.getScheme();
        String host = uri.getHost();

        if (scheme == null || host == null) return true;

        if ("http".equalsIgnoreCase(scheme)
                && "127.0.0.1".equals(host)
                && uri.getPort() == 5000) {
            return "/".equals(uri.getPath()) ? false : true;
        }

        if ("http".equalsIgnoreCase(scheme)
                || "https".equalsIgnoreCase(scheme)) {
            ouvrirLienQuetta(url, false);
            return true;
        }

        return true;
    }

    private SecretKey obtenirCle() throws Exception {
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);

        if (ks.containsAlias(KEY_ALIAS)) {
            KeyStore.SecretKeyEntry entry =
                    (KeyStore.SecretKeyEntry) ks.getEntry(KEY_ALIAS, null);
            return entry.getSecretKey();
        }

        KeyGenerator generator = KeyGenerator.getInstance(
                KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");

        generator.init(new KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build());

        return generator.generateKey();
    }

    private void enregistrerToken(String token) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, obtenirCle());

        byte[] encrypted = cipher.doFinal(token.getBytes("UTF-8"));
        byte[] iv = cipher.getIV();
        byte[] combined = new byte[iv.length + encrypted.length];

        System.arraycopy(iv, 0, combined, 0, iv.length);
        System.arraycopy(encrypted, 0, combined, iv.length, encrypted.length);

        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(TOKEN_KEY,
                        Base64.encodeToString(combined, Base64.NO_WRAP))
                .apply();
    }

    private String lireToken() {
        try {
            String stored = getSharedPreferences(PREFS, MODE_PRIVATE)
                    .getString(TOKEN_KEY, null);
            if (stored == null) return null;

            byte[] combined = Base64.decode(stored, Base64.NO_WRAP);
            if (combined.length <= 12) return null;

            byte[] iv = new byte[12];
            byte[] encrypted = new byte[combined.length - 12];

            System.arraycopy(combined, 0, iv, 0, 12);
            System.arraycopy(combined, 12, encrypted, 0, encrypted.length);

            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, obtenirCle(),
                    new GCMParameterSpec(128, iv));

            return new String(cipher.doFinal(encrypted), "UTF-8");
        } catch (Exception e) {
            return null;
        }
    }

    private void demanderToken() {
        final EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        input.setHint("Clé API PR.SOCIAL");

        new AlertDialog.Builder(this)
                .setTitle("Configuration PR.SOCIAL")
                .setMessage("Entre ta clé API. Elle sera chiffrée sur cet appareil.")
                .setView(input)
                .setCancelable(false)
                .setPositiveButton("Enregistrer",
                        new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        String token = input.getText().toString().trim();
                        if (token.isEmpty()) {
                            demanderToken();
                            return;
                        }
                        try {
                            enregistrerToken(token);
                            demarrerBackend(token);
                        } catch (Exception e) {
                            afficherErreur("Impossible de protéger la clé API.");
                        }
                    }
                })
                .show();
    }


    private void ouvrirLienQuetta(String url, boolean instagramOnly) {
        runOnUiThread(() -> {
            try {
                Uri uri = Uri.parse(url);
                String scheme = uri.getScheme();
                String host = uri.getHost();

                boolean webLink = ("https".equalsIgnoreCase(scheme)
                        || "http".equalsIgnoreCase(scheme))
                        && host != null
                        && uri.getUserInfo() == null;

                boolean instagram = host != null
                        && ("instagram.com".equalsIgnoreCase(host)
                        || host.toLowerCase().endsWith(".instagram.com"));

                if (!webLink || (instagramOnly && !instagram)) {
                    Toast.makeText(this, "Lien invalide.", Toast.LENGTH_LONG).show();
                    return;
                }

                Intent intent = new Intent(Intent.ACTION_VIEW, uri);
                intent.setPackage("net.quetta.browser");
                intent.addCategory(Intent.CATEGORY_BROWSABLE);

                SharedPreferences diag = getSharedPreferences("kps_access_diag", MODE_PRIVATE);
                if (instagramOnly) {
                    diag.edit()
                            .putString("profile", "")
                            .putLong("scan_time", 0)
                            .putLong("quetta_time", 0)
                            .putString("quetta_package", "")
                            .putLong("task_open_requested_at", 0)
                            .commit();
                }

                if (instagramOnly) {
                    diag.edit()
                            .putLong("task_open_requested_at", System.currentTimeMillis())
                            .commit();
                }

                startActivity(intent);
                retourInstagram = instagram;

            } catch (Exception e) {
                retourInstagram = false;
                Toast.makeText(
                        this,
                        "Quetta ne peut pas ouvrir ce lien. Aucun autre navigateur ne sera utilisé.",
                        Toast.LENGTH_LONG
                ).show();
            }
        });
    }

    @JavascriptInterface
    public boolean isQuettaProfileReady(String expectedProfile) {
        if (expectedProfile == null || expectedProfile.trim().isEmpty()) return false;

        SharedPreferences p = getSharedPreferences("kps_access_diag", MODE_PRIVATE);
        long now = System.currentTimeMillis();
        long requestedAt = p.getLong("task_open_requested_at", 0);
        long scanTime = p.getLong("scan_time", 0);
        long quettaTime = p.getLong("quetta_time", 0);

        String expected = expectedProfile.trim().replace("@", "")
                .toLowerCase(java.util.Locale.ROOT);
        String detected = p.getString("profile", "").trim()
                .replace("@", "").toLowerCase(java.util.Locale.ROOT);

        return p.getBoolean("service_connected", false)
                && now - p.getLong("service_time", 0) < 30000
                && requestedAt > 0
                && scanTime >= requestedAt
                && quettaTime >= requestedAt
                && now - scanTime < 10000
                && now - quettaTime < 10000
                && "net.quetta.browser".equals(
                        p.getString("quetta_package", ""))
                && expected.equals(detected);
    }

    @JavascriptInterface
    public int getQuettaFollowButtonState(String expectedProfile) {
        if (!isQuettaProfileReady(expectedProfile)) return 0;

        SharedPreferences p = getSharedPreferences(
                "kps_access_diag", MODE_PRIVATE
        );
        return p.getInt("button_state", 0);
    }

    @JavascriptInterface
    public void ouvrirInstagram(String url) {
        if (url == null) return;
        ouvrirLienQuetta(url, true);
    }

    @JavascriptInterface
    public void ouvrirLienExterne(String url) {
        if (url == null) return;
        ouvrirLienQuetta(url, false);
    }

    @JavascriptInterface
    public void changerCleApi() {
        runOnUiThread(() -> {
            EditText input = new EditText(MainActivity.this);
            input.setSingleLine(true);
            input.setInputType(InputType.TYPE_CLASS_TEXT
                    | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            input.setHint("Nouvelle clé API PR.SOCIAL");

            new AlertDialog.Builder(MainActivity.this)
                    .setTitle("Remplacer la clé API")
                    .setMessage("La nouvelle clé sera chiffrée sur cet appareil.")
                    .setView(input)
                    .setNegativeButton("Annuler", null)
                    .setPositiveButton("Enregistrer", (dialog, which) -> {
                        String token = input.getText().toString().trim();
                        if (token.isEmpty()) {
                            Toast.makeText(MainActivity.this,
                                    "Clé API vide.", Toast.LENGTH_LONG).show();
                            return;
                        }

                        try {
                            enregistrerToken(token);

                            if (Python.isStarted()) {
                                Python.getInstance()
                                        .getModule("server")
                                        .callAttr("set_api_token", token);
                            } else {
                                demarrerBackend(token);
                            }

                            Toast.makeText(MainActivity.this,
                                    "Nouvelle clé enregistrée.",
                                    Toast.LENGTH_LONG).show();

                            webView.post(() -> webView.evaluateJavascript(
                                    "chargerServices(); chargerComptes();", null));

                        } catch (Exception e) {
                            afficherErreur("Impossible de remplacer la clé API.");
                        }
                    })
                    .show();
        });
    }

    private File copierInterface() throws Exception {
        File html = new File(getFilesDir(), "index.html");
        try (InputStream in = getAssets().open("index.html");
             FileOutputStream out = new FileOutputStream(html)) {
            byte[] buffer = new byte[8192];
            int count;
            while ((count = in.read(buffer)) != -1) {
                out.write(buffer, 0, count);
            }
        }
        return html;
    }

    private boolean serveurDejaActif() {
        HttpURLConnection connection = null;
        try {
            URL url = new URL("http://127.0.0.1:5000/health");
            connection = (HttpURLConnection) url.openConnection();
            authentifierConnexionLocale(connection);
            connection.setConnectTimeout(1000);
            connection.setReadTimeout(1000);
            connection.setRequestMethod("GET");
            return verifierSanteAuthentifiee(connection);
        } catch (Exception e) {
            return false;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private void demarrerBackend(final String token) {
        if (backendLance) return;
        backendLance = true;

        try {
            final File html = copierInterface();
            final String localToken = obtenirJetonLocal();

            Thread serverThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    try {
                        if (serveurDejaActif()) {
                            return;
                        }

                        if (!Python.isStarted()) {
                            Python.start(new AndroidPlatform(getApplicationContext()));
                        }

                        PyObject module = Python.getInstance().getModule("server");

                        module.callAttr(
                                "configure_android",
                                getFilesDir().getAbsolutePath(),
                                token,
                                "",
                                "https://api.pr.social/api/v1",
                                html.getAbsolutePath(),
                                localToken
                        );

                        module.callAttr("start_server");
                    } catch (Exception e) {
                        backendLance = false;
                        afficherErreur("Erreur serveur : " + e.getMessage());
                    }
                }
            });
            serverThread.start();

            Thread waitThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    boolean ready = false;

                    for (int i = 0; i < 30; i++) {
                        HttpURLConnection connection = null;
                        try {
                            URL url = new URL("http://127.0.0.1:5000/health");
                            connection = (HttpURLConnection) url.openConnection();
                            authentifierConnexionLocale(connection);
                            connection.setConnectTimeout(1000);
                            connection.setReadTimeout(1000);
                            connection.setRequestMethod("GET");

                            if (verifierSanteAuthentifiee(connection)) {
                                ready = true;
                                break;
                            }
                        } catch (Exception ignored) {
                        } finally {
                            if (connection != null) connection.disconnect();
                        }

                        try {
                            Thread.sleep(500);
                        } catch (InterruptedException e) {
                            Thread.currentThread().interrupt();
                            break;
                        }
                    }

                    final boolean serverReady = ready;
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            if (serverReady) {
                                resoudreErreurActive("application");
                                resoudreErreurActive("serveur");
                                chargerInterfaceProtegee();
                            } else {
                                backendLance = false;
                                afficherErreur("serveur", "Le serveur n'a pas démarré ou son authentification a échoué.");
                            }
                        }
                    });
                }
            });
            waitThread.start();

        } catch (Exception e) {
            backendLance = false;
            afficherErreur("Chargement de l'interface impossible : " + e.getMessage());
        }
    }

    private void actualiserVueErreursActives() {
        if (flottantErreursTitre == null
                || flottantErreursConteneur == null) return;

        flottantErreursConteneur.removeAllViews();

        if (erreursActives.isEmpty()) {
            flottantErreursTitre.setVisibility(View.GONE);
            flottantErreursConteneur.setVisibility(View.GONE);
            return;
        }

        flottantErreursTitre.setText(
                "⚠ ERREURS ACTIVES (" + erreursActives.size() + ")");
        flottantErreursTitre.setVisibility(View.VISIBLE);
        flottantErreursConteneur.setVisibility(View.VISIBLE);

        for (java.util.Map.Entry<String, String> erreur
                : erreursActives.entrySet()) {
            TextView ligne = new TextView(this);
            ligne.setText("• " + erreur.getValue());
            ligne.setTextColor(Color.rgb(255, 115, 115));
            ligne.setTextSize(11);
            ligne.setPadding(dp(4), dp(3), dp(4), dp(3));
            flottantErreursConteneur.addView(ligne);
        }
    }

    private void signalerErreurActive(
            final String categorie, final String message) {
        runOnUiThread(() -> {
            erreursActives.put(categorie, message);
            actualiserVueErreursActives();
        });
    }

    private void resoudreErreurActive(final String categorie) {
        runOnUiThread(() -> {
            erreursActives.remove(categorie);
            actualiserVueErreursActives();
        });
    }

    private void afficherErreur(final String message) {
        afficherErreur("application", message);
    }

    private void afficherErreur(
            final String categorie, final String message) {
        signalerErreurActive(categorie, message);
        runOnUiThread(() -> Toast.makeText(
                MainActivity.this, message, Toast.LENGTH_LONG).show());
    }

    @Override
    protected void onResume() {
        super.onResume();

        if (retourInstagram && webView != null) {
            retourInstagram = false;
            webView.postDelayed(new Runnable() {
                @Override
                public void run() {
                    webView.evaluateJavascript(
                            "window.dispatchEvent(new Event('instagramReturned'));",
                            null
                    );
                }
            }, 500);
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }


    private WindowManager fenetreFlottante;
    private View panneauFlottant;
    private TextView flottantStatut;
    private TextView flottantFaites, flottantConfirmees;
    private TextView flottantNonConfirmees, flottantGains;
    private TextView flottantDelai;
    private TextView flottantMiniStats;
    private LinearLayout detailsFlottants;
    private Button basculeDetailsFlottants;
    private boolean delaiActifPrecedent = false;
    private TextView flottantErreursTitre;
    private LinearLayout flottantErreursConteneur;
    private final java.util.LinkedHashMap<String, String> erreursActives =
            new java.util.LinkedHashMap<>();
    private TextView flottantDiagnosticRegistre;
    private TextView flottantDiagnosticTotal;
    private TextView flottantDiagnosticEtat;
    private TextView flottantAccessService;
    private TextView flottantAccessProfil, flottantAccessBouton;
    private View flottantVoyantFollow;
    private final Runnable flottantVoyantRunnable = () -> actualiserVoyantFollow();
    private GraphiqueFlottant graphiqueFlottant;
    private double gainsFlottants = 0;
    private boolean tacheEnCours = false, tacheEnAttente = false;

    private int dp(float valeur) {
        return (int) (valeur * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void memoriserTaillePanneau(WindowManager.LayoutParams params) {
        float densite = getResources().getDisplayMetrics().density;
        getSharedPreferences("lmfk_panel", MODE_PRIVATE).edit()
                .putInt("width_dp", Math.round(params.width / densite))
                .putInt("height_dp", Math.round(params.height / densite))
                .apply();
    }

    @android.webkit.JavascriptInterface
    public void demarrerTravailDepuisPanneau() {
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "if(typeof activerTravail==='function'){activerTravail();}",
                        null);
            }
        });
    }

    @android.webkit.JavascriptInterface
    public void arreterTravailDepuisPanneau() {
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "if(typeof arreterTravail==='function'){arreterTravail();}",
                        null);
            }
        });
    }

    @android.webkit.JavascriptInterface
    public void libererTacheDepuisPanneau() {
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "if(typeof libererAncienneTache==='function'){libererAncienneTache();}",
                        null);
            }
        });
    }

    @android.webkit.JavascriptInterface
    public void activerModeFlottant() {
        runOnUiThread(() -> {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    && !Settings.canDrawOverlays(MainActivity.this)) {
                Intent intent = new Intent(
                        Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:" + getPackageName())
                );
                startActivity(intent);
                Toast.makeText(MainActivity.this,
                        "Autorise l'affichage par-dessus les autres applications.",
                        Toast.LENGTH_LONG).show();
                return;
            }
            afficherPanneauFlottant();
        });
    }


    @android.webkit.JavascriptInterface
    public void mettreAJourStatsFlottantes(
            int faites, int confirmees, int nonConfirmees,
            double earned, boolean enCours, boolean enAttente,
            String etatPanneau, String delai) {
        runOnUiThread(() -> {
            gainsFlottants = Math.max(0, earned);
            tacheEnCours = enCours;
            tacheEnAttente = enAttente;

            if (flottantMiniStats != null)
                flottantMiniStats.setText(
                        "✓ " + Math.max(0, confirmees)
                        + "   ⌛ " + Math.max(0, nonConfirmees)
                        + "   $" + String.format(
                                java.util.Locale.US, "%.4f", gainsFlottants));

            if (flottantFaites != null)
                flottantFaites.setText(
                        "✓ Tâches faites : " + Math.max(0, faites));

            if (flottantConfirmees != null)
                flottantConfirmees.setText(
                        "Confirmées : " + Math.max(0, confirmees));

            if (flottantNonConfirmees != null)
                flottantNonConfirmees.setText(
                        "Non confirmées : " + Math.max(0, nonConfirmees));

            if (flottantGains != null)
                flottantGains.setText(String.format(
                        java.util.Locale.US,
                        "Gains : $%.5f", gainsFlottants));

            if (flottantStatut != null)
                flottantStatut.setText(
                        etatPanneau == null ? "" : etatPanneau);

            boolean delaiActif = delai != null && !delai.trim().isEmpty();
            if (flottantDelai != null) {
                flottantDelai.setText(delaiActif ? delai : "");
                flottantDelai.setVisibility(
                        delaiActif ? View.VISIBLE : View.GONE);
            }

            if (delaiActif && !delaiActifPrecedent) {
                if (detailsFlottants != null) {
                    detailsFlottants.setVisibility(View.VISIBLE);
                }
                if (basculeDetailsFlottants != null) {
                    basculeDetailsFlottants.setText("−");
                }
                if (panneauFlottant != null && fenetreFlottante != null) {
                    ViewGroup.LayoutParams lp = panneauFlottant.getLayoutParams();
                    if (lp instanceof WindowManager.LayoutParams
                            && lp.height < dp(220)) {
                        WindowManager.LayoutParams wp =
                                (WindowManager.LayoutParams) lp;
                        wp.height = dp(220);
                        fenetreFlottante.updateViewLayout(panneauFlottant, wp);
                        memoriserTaillePanneau(wp);
                    }
                }
            }
            delaiActifPrecedent = delaiActif;
        });
    }

    private void actualiserDiagnosticFlottant() {
        Thread diagnosticThread = new Thread(() -> {
            HttpURLConnection connection = null;
            try {
                URL url = new URL("http://127.0.0.1:5000/api/diagnostics");
                connection = (HttpURLConnection) url.openConnection();
                connection.setConnectTimeout(2500);
                connection.setReadTimeout(2500);
                connection.setRequestMethod("GET");
                authentifierConnexionLocale(connection);

                int code = connection.getResponseCode();
                java.io.InputStream flux = code >= 200 && code < 400
                        ? connection.getInputStream()
                        : connection.getErrorStream();

                if (flux == null) throw new Exception("Réponse vide");

                java.io.BufferedReader lecteur = new java.io.BufferedReader(
                        new java.io.InputStreamReader(flux, "UTF-8"));
                StringBuilder contenu = new StringBuilder();
                String ligne;
                while ((ligne = lecteur.readLine()) != null) {
                    contenu.append(ligne);
                }
                lecteur.close();

                org.json.JSONObject data =
                        new org.json.JSONObject(contenu.toString());

                if (code != 200 || !data.optBoolean("ok", false)) {
                    throw new Exception("Diagnostic indisponible");
                }

                String registre = data.optString("registry", "inconnu");
                int total = data.optInt("total_records", 0);
                int likes = data.optInt("likes", 0);
                int follows = data.optInt("follows", 0);
                double earned = data.optDouble("earned", 0);

                runOnUiThread(() -> {
                    resoudreErreurActive("diagnostics");
                    if (flottantDiagnosticRegistre != null) {
                        flottantDiagnosticRegistre.setText(
                                "📁 " + registre);
                    }
                    if (flottantDiagnosticTotal != null) {
                        flottantDiagnosticTotal.setText(
                                "🏅 " + total);
                    }
                    if (flottantDiagnosticEtat != null) {
                        flottantDiagnosticEtat.setText(String.format(
                                java.util.Locale.US,
                                "DIAGNOSTIC : OK  |  Gains : $%.5f",
                                earned));
                    }
                });
            } catch (Exception e) {
                signalerErreurActive("diagnostics", "Lecture du diagnostic impossible : " + e.getMessage());
                runOnUiThread(() -> {
                    if (flottantDiagnosticRegistre != null) {
                        flottantDiagnosticRegistre.setText(
                                "REGISTRE : Indisponible");
                    }
                    if (flottantDiagnosticEtat != null) {
                        flottantDiagnosticEtat.setText(
                                "DIAGNOSTIC : Erreur de lecture");
                    }
                });
            } finally {
                if (connection != null) connection.disconnect();
            }
        });
        diagnosticThread.start();
    }


    private void actualiserRecompensesGraphique() {
        Thread thread = new Thread(() -> {
            HttpURLConnection connection = null;
            try {
                URL url = new URL("http://127.0.0.1:5000/api/rewards");
                connection = (HttpURLConnection) url.openConnection();
                connection.setConnectTimeout(3000);
                connection.setReadTimeout(3000);
                connection.setRequestMethod("GET");
                authentifierConnexionLocale(connection);

                if (connection.getResponseCode() != 200) {
                    throw new Exception("Récompenses indisponibles");
                }

                java.io.BufferedReader reader = new java.io.BufferedReader(
                        new java.io.InputStreamReader(
                                connection.getInputStream(), "UTF-8"));

                StringBuilder contenu = new StringBuilder();
                String ligne;
                while ((ligne = reader.readLine()) != null) {
                    contenu.append(ligne);
                }
                reader.close();

                org.json.JSONObject json =
                        new org.json.JSONObject(contenu.toString());

                if (!json.optBoolean("ok", false)) {
                    throw new Exception("Registre invalide");
                }

                org.json.JSONArray records = json.optJSONArray("records");
                java.util.TreeMap<String, double[]> jours =
                        new java.util.TreeMap<>();

                if (records != null) {
                    for (int i = 0; i < records.length(); i++) {
                        org.json.JSONObject record = records.optJSONObject(i);
                        if (record == null) continue;

                        String date = record.optString("date", "");
                        if (date.length() < 10) continue;

                        double montant = record.optDouble("reward", -1);
                        if (!Double.isFinite(montant) || montant < 0) continue;

                        String jour = date.substring(0, 10);
                        double[] bougie = jours.get(jour);

                        if (bougie == null) {
                            jours.put(jour, new double[]{
                                    montant, montant, montant, montant
                            });
                        } else {
                            bougie[1] = Math.max(bougie[1], montant);
                            bougie[2] = Math.min(bougie[2], montant);
                            bougie[3] = montant;
                        }
                    }
                }

                java.util.ArrayList<double[]> resultat =
                        new java.util.ArrayList<>(jours.values());

                runOnUiThread(() -> {
                    resoudreErreurActive("recompenses");
                    if (graphiqueFlottant != null) {
                        graphiqueFlottant.setBougies(resultat);
                    }
                });

            } catch (Exception e) {
                signalerErreurActive("recompenses", "Chargement des récompenses impossible : " + e.getMessage());
                runOnUiThread(() -> {
                    if (graphiqueFlottant != null) {
                        graphiqueFlottant.setBougies(
                                new java.util.ArrayList<>());
                    }
                });
            } finally {
                if (connection != null) connection.disconnect();
            }
        });
        thread.start();
    }

    private class GraphiqueFlottant extends View {
        private final Paint peinture = new Paint(Paint.ANTI_ALIAS_FLAG);
        private java.util.ArrayList<double[]> bougies =
                new java.util.ArrayList<>();

        GraphiqueFlottant() {
            super(MainActivity.this);
        }

        void setBougies(java.util.ArrayList<double[]> valeurs) {
            bougies = valeurs;
            invalidate();
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);

            float gauche = dp(12);
            float droite = getWidth() - dp(12);
            float haut = dp(18);
            float bas = getHeight() - dp(22);

            peinture.setStyle(Paint.Style.STROKE);
            peinture.setStrokeWidth(dp(1));
            peinture.setColor(Color.rgb(48, 61, 82));

            for (int i = 0; i < 4; i++) {
                float y = haut + (bas - haut) * i / 3f;
                canvas.drawLine(gauche, y, droite, y, peinture);
            }

            peinture.setStyle(Paint.Style.FILL);
            peinture.setTextSize(dp(10));
            peinture.setColor(Color.rgb(180, 193, 215));
            peinture.setTextAlign(Paint.Align.LEFT);

            canvas.drawText("RÉCOMPENSES / JOUR",
                    gauche, dp(12), peinture);

            if (bougies.isEmpty()) {
                peinture.setTextAlign(Paint.Align.CENTER);
                peinture.setTextSize(dp(12));
                canvas.drawText("En attente de récompenses confirmées",
                        getWidth() / 2f, getHeight() / 2f, peinture);
                return;
            }

            double minimum = Double.MAX_VALUE;
            double maximum = -Double.MAX_VALUE;

            for (double[] b : bougies) {
                minimum = Math.min(minimum, b[2]);
                maximum = Math.max(maximum, b[1]);
            }

            if (maximum == minimum) {
                maximum += 0.00001;
                minimum = Math.max(0, minimum - 0.00001);
            }

            final double min = minimum;
            final double amplitude = maximum - minimum;

            float zone = droite - gauche;
            float largeur = Math.max(dp(3),
                    Math.min(dp(12), zone / (bougies.size() * 2f)));
            float pas = zone / bougies.size();

            for (int i = 0; i < bougies.size(); i++) {
                double[] b = bougies.get(i);
                float x = gauche + pas * (i + 0.5f);

                float yHaut = bas - (float)
                        ((b[1] - min) / amplitude) * (bas - haut);
                float yBas = bas - (float)
                        ((b[2] - min) / amplitude) * (bas - haut);
                float yOuverture = bas - (float)
                        ((b[0] - min) / amplitude) * (bas - haut);
                float yCloture = bas - (float)
                        ((b[3] - min) / amplitude) * (bas - haut);

                boolean hausse = b[3] >= b[0];
                int couleur = hausse
                        ? Color.rgb(38, 210, 139)
                        : Color.rgb(239, 83, 100);

                peinture.setColor(couleur);
                peinture.setStrokeWidth(dp(1.5f));
                peinture.setStyle(Paint.Style.STROKE);
                canvas.drawLine(x, yHaut, x, yBas, peinture);

                peinture.setStyle(Paint.Style.FILL);
                float corpsHaut = Math.min(yOuverture, yCloture);
                float corpsBas = Math.max(yOuverture, yCloture);

                if (corpsBas - corpsHaut < dp(2)) {
                    corpsBas = corpsHaut + dp(2);
                }

                canvas.drawRect(
                        x - largeur / 2f, corpsHaut,
                        x + largeur / 2f, corpsBas, peinture);
            }
        }
    }

    private String nomsTaille(int index) {
        String[] noms = {"Petit", "Moyen", "Grand"};
        return noms[index];
    }

    private GradientDrawable creerFondFlottant(int haut, int bas, int bordure) {
        GradientDrawable fond = new GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM, new int[]{haut, bas});
        fond.setCornerRadius(dp(12));
        fond.setStroke(dp(1), bordure);
        return fond;
    }

    private void styliserBoutonFlottant(Button bouton, int haut, int bas, int bordure) {
        bouton.setBackground(creerFondFlottant(haut, bas, bordure));
        bouton.setTextColor(Color.WHITE);
        bouton.setTypeface(null, android.graphics.Typeface.BOLD);
        bouton.setElevation(dp(5));
        bouton.setPadding(dp(5), dp(2), dp(5), dp(2));
        bouton.setAllCaps(false);
        bouton.setMinHeight(dp(34));
    }

    private void afficherPanneauFlottant() {
        if (panneauFlottant != null) return;

        fenetreFlottante = (WindowManager) getSystemService(WINDOW_SERVICE);

        LinearLayout panneau = new LinearLayout(this);
        panneau.setOrientation(LinearLayout.VERTICAL);
        panneau.setPadding(dp(8), dp(6), dp(8), dp(6));

        GradientDrawable fond = new GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                new int[]{Color.rgb(31,48,83), Color.rgb(12,20,39), Color.rgb(20,15,48)});
        fond.setCornerRadius(dp(22));
        fond.setStroke(dp(2), Color.rgb(65,205,255));
        panneau.setBackground(fond);
        panneau.setElevation(dp(14));

        TextView titre = new TextView(this);
        titre.setText("◆  LMFK BOT");
        titre.setTextColor(Color.rgb(105,225,255));
        titre.setTextSize(16);
        titre.setLetterSpacing(0.08f);
        titre.setTypeface(null, android.graphics.Typeface.BOLD);
        titre.setShadowLayer(dp(7), 0, 0, Color.rgb(0,180,255));
        titre.setPadding(dp(5), dp(4), dp(2), dp(6));
        LinearLayout entete = new LinearLayout(this);
        entete.setOrientation(LinearLayout.HORIZONTAL);
        entete.setGravity(Gravity.CENTER_VERTICAL);

        TextView poignee = new TextView(this);
        poignee.setText("↔");
        poignee.setTextColor(Color.rgb(175, 155, 255));
        poignee.setTextSize(25);
        poignee.setGravity(Gravity.CENTER);
        entete.addView(poignee, new LinearLayout.LayoutParams(dp(30), dp(34)));
        flottantVoyantFollow = new View(this);
        flottantVoyantFollow.setContentDescription("État Follow Instagram");
        LinearLayout.LayoutParams voyantParams = new LinearLayout.LayoutParams(dp(11), dp(11));
        voyantParams.setMargins(dp(3), 0, dp(9), 0);
        entete.addView(flottantVoyantFollow, voyantParams);

        entete.addView(titre, new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));

        basculeDetailsFlottants = new Button(this);
        Button bascule = basculeDetailsFlottants;
        bascule.setText("＋");
        bascule.setContentDescription("Afficher ou masquer les détails");
        bascule.setTextSize(17);
        styliserBoutonFlottant(bascule, Color.rgb(55,110,165), Color.rgb(24,49,88), Color.rgb(80,195,255));
        entete.addView(bascule, new LinearLayout.LayoutParams(dp(42), dp(34)));

        Button fermer = new Button(this);
        fermer.setText("❌");
        fermer.setContentDescription("Fermer");
        fermer.setTextSize(15);
        styliserBoutonFlottant(fermer, Color.rgb(170,55,75), Color.rgb(85,25,48), Color.rgb(255,105,125));
        entete.addView(fermer, new LinearLayout.LayoutParams(dp(34), dp(34)));

        panneau.addView(entete);

        flottantMiniStats = new TextView(this);
        flottantMiniStats.setText("✓ 0   ⌛ 0   $0.0000");
        flottantMiniStats.setTextColor(Color.rgb(225, 232, 248));
        flottantMiniStats.setTextSize(12);
        flottantMiniStats.setSingleLine(true);
        flottantMiniStats.setGravity(Gravity.CENTER_VERTICAL);
        flottantMiniStats.setPadding(dp(9), dp(7), dp(9), dp(7));
        flottantMiniStats.setBackground(creerFondFlottant(Color.rgb(31,55,83), Color.rgb(17,31,53), Color.rgb(45,155,210)));
        panneau.addView(flottantMiniStats);

        detailsFlottants = new LinearLayout(this);
        detailsFlottants.setOrientation(LinearLayout.VERTICAL);
        detailsFlottants.setVisibility(View.GONE);

        bascule.setOnClickListener(v -> {
            boolean ouvrir = detailsFlottants.getVisibility() != View.VISIBLE;
            detailsFlottants.setVisibility(ouvrir ? View.VISIBLE : View.GONE);
            bascule.setText(ouvrir ? "−" : "＋");
        });

        flottantStatut = new TextView(this);
        flottantStatut.setText("Aucune tâche en cours");
        flottantStatut.setTextColor(Color.rgb(255, 190, 90));
        flottantStatut.setTextSize(12);
        flottantStatut.setTypeface(null, android.graphics.Typeface.BOLD);
        flottantStatut.setBackground(creerFondFlottant(Color.rgb(65,53,36), Color.rgb(39,32,29), Color.rgb(210,155,75)));
        flottantStatut.setPadding(dp(8), dp(7), dp(8), dp(7));
        detailsFlottants.addView(flottantStatut);

        flottantErreursTitre = new TextView(this);
        flottantErreursTitre.setTextColor(Color.rgb(255, 115, 115));
        flottantErreursTitre.setTextSize(12);
        flottantErreursTitre.setPadding(dp(4), dp(5), dp(4), dp(2));
        flottantErreursTitre.setVisibility(View.GONE);
        detailsFlottants.addView(flottantErreursTitre);

        flottantErreursConteneur = new LinearLayout(this);
        flottantErreursConteneur.setOrientation(LinearLayout.VERTICAL);
        flottantErreursConteneur.setVisibility(View.GONE);
        detailsFlottants.addView(flottantErreursConteneur);
        actualiserVueErreursActives();

        flottantAccessService = null;
        flottantAccessProfil = null;
        flottantAccessBouton = null;

        flottantFaites = new TextView(this);
        flottantConfirmees = new TextView(this);
        flottantNonConfirmees = new TextView(this);
        flottantGains = new TextView(this);
        flottantDelai = new TextView(this);

        TextView[] statistiques = {
            flottantFaites,
            flottantConfirmees,
            flottantNonConfirmees,
            flottantGains
        };

        for (TextView statistique : statistiques) {
            statistique.setTextColor(Color.rgb(220, 228, 242));
            statistique.setTextSize(12);
            statistique.setGravity(Gravity.CENTER_VERTICAL);
            statistique.setSingleLine(true);
            statistique.setPadding(dp(8), dp(4), dp(8), dp(4));
            statistique.setBackground(creerFondFlottant(Color.rgb(34,49,75), Color.rgb(20,31,53), Color.rgb(55,105,155)));
        }

        flottantDelai.setTextColor(Color.rgb(175, 200, 225));
        flottantDelai.setTextSize(11);
        flottantDelai.setSingleLine(false);
        flottantDelai.setGravity(Gravity.TOP | Gravity.START);
        flottantDelai.setHorizontallyScrolling(false);
        flottantDelai.setPadding(dp(8), dp(7), dp(8), dp(7));
        flottantDelai.setBackground(creerFondFlottant(Color.rgb(30,54,72), Color.rgb(17,32,48), Color.rgb(50,170,195)));
        flottantDelai.setVisibility(View.GONE);

        for (TextView statistique : statistiques) {
            detailsFlottants.addView(statistique,
                    new LinearLayout.LayoutParams(
                            LinearLayout.LayoutParams.MATCH_PARENT, dp(27)));
        }

        detailsFlottants.addView(flottantDelai);

        TextView titreLimites = new TextView(this);
        titreLimites.setText("◈  LIMITES PR.SOCIAL");
        titreLimites.setTextColor(Color.rgb(125, 195, 245));
        titreLimites.setTextSize(11);
        titreLimites.setTypeface(null, android.graphics.Typeface.BOLD);
        titreLimites.setPadding(dp(5), dp(10), dp(5), dp(5));
        detailsFlottants.addView(titreLimites);

        String[] textesLimites = {
                "⚡ API\n60 req/min • 50 000/jour",
                "✓ TÂCHES\n25 000 maximum/jour",
                "◉ COMPTES\n500 comptes liés",
                "⏱ SERVICE\nDélai : 15 secondes",
                "＋ FOLLOW / HEURE\n25 maximum observés",
                "◷ FOLLOW / JOUR\n75 maximum observés"
        };

        for (int j = 0; j < textesLimites.length; j += 2) {
            LinearLayout ligneLimites = new LinearLayout(this);
            ligneLimites.setOrientation(LinearLayout.HORIZONTAL);

            for (int k = j; k < Math.min(j + 2, textesLimites.length); k++) {
                TextView carteLimite = new TextView(this);
                carteLimite.setText(textesLimites[k]);
                carteLimite.setTextColor(Color.rgb(220, 232, 247));
                carteLimite.setTextSize(10);
                carteLimite.setGravity(Gravity.CENTER_VERTICAL);
                carteLimite.setSingleLine(false);
                carteLimite.setPadding(dp(8), dp(6), dp(5), dp(6));
                carteLimite.setBackground(creerFondFlottant(
                        Color.rgb(35, 56, 83),
                        Color.rgb(18, 31, 51),
                        Color.rgb(68, 115, 170)));

                LinearLayout.LayoutParams carteParams =
                        new LinearLayout.LayoutParams(0, dp(48), 1f);
                carteParams.setMargins(dp(2), dp(2), dp(2), dp(2));
                ligneLimites.addView(carteLimite, carteParams);
            }

            detailsFlottants.addView(ligneLimites,
                    new LinearLayout.LayoutParams(
                            LinearLayout.LayoutParams.MATCH_PARENT,
                            LinearLayout.LayoutParams.WRAP_CONTENT));
        }

        LinearLayout tailles = new LinearLayout(this);
        tailles.setOrientation(LinearLayout.HORIZONTAL);
        String[] icones = {"−", "□", "▣"};
        int[] largeurs = {260, 300, 330};
        int[] hauteurs = {220, 250, 280};

        final WindowManager.LayoutParams params =
                new WindowManager.LayoutParams(
                        dp(getSharedPreferences("lmfk_panel", MODE_PRIVATE)
                                .getInt("width_dp", 300)),
                        dp(getSharedPreferences("lmfk_panel", MODE_PRIVATE)
                                .getInt("height_dp", 125)),
                        Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                                ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                                : WindowManager.LayoutParams.TYPE_PHONE,
                        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
                        PixelFormat.TRANSLUCENT);

        params.gravity = Gravity.TOP | Gravity.START;
        params.x = dp(12);
        params.y = dp(80);

        for (int i = 0; i < icones.length; i++) {
            final int index = i;
            Button taille = new Button(this);
            taille.setText(icones[i]);
            taille.setContentDescription(nomsTaille(index));
            taille.setTextSize(20);
            styliserBoutonFlottant(taille, Color.rgb(65,105,160), Color.rgb(25,43,76), Color.rgb(75,175,235));
            tailles.addView(taille, new LinearLayout.LayoutParams(0,
                    dp(32), 1));
            taille.setOnClickListener(v -> {
                int maxW = getResources().getDisplayMetrics().widthPixels - dp(20);
                int maxH = getResources().getDisplayMetrics().heightPixels - dp(50);
                params.width = Math.min(dp(largeurs[index]), maxW);
                params.height = Math.min(dp(hauteurs[index]), maxH);
                if (panneauFlottant != null) {
                    fenetreFlottante.updateViewLayout(panneauFlottant, params);
                    memoriserTaillePanneau(params);
                }
            });
        }
        detailsFlottants.addView(tailles);

        android.widget.ScrollView defilementDetails =
                new android.widget.ScrollView(this);
        defilementDetails.setFillViewport(false);
        defilementDetails.setVerticalScrollBarEnabled(true);
        defilementDetails.addView(detailsFlottants,
                new android.widget.ScrollView.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT));

        panneau.addView(defilementDetails,
                new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout commandes = new LinearLayout(this);
        commandes.setOrientation(LinearLayout.HORIZONTAL);

        Button pleinEcran = new Button(this);
        pleinEcran.setText("⛶");
        pleinEcran.setContentDescription("Plein écran");
        pleinEcran.setTextSize(23);
        styliserBoutonFlottant(pleinEcran, Color.rgb(60,105,155), Color.rgb(25,43,76), Color.rgb(75,175,235));
        commandes.addView(pleinEcran, new LinearLayout.LayoutParams(0,
                dp(34), 1));

        Button demarrer = new Button(this);
        demarrer.setText("▶");
        demarrer.setContentDescription("Activer le travail");
        demarrer.setTextSize(17);
        styliserBoutonFlottant(demarrer, Color.rgb(25,190,130), Color.rgb(10,91,75), Color.rgb(75,255,190));
        commandes.addView(demarrer,
                new LinearLayout.LayoutParams(0, dp(38), 1));
        demarrer.setOnClickListener(v -> demarrerTravailDepuisPanneau());

        Button arreter = new Button(this);
        arreter.setText("■");
        arreter.setContentDescription("Arrêter le travail");
        arreter.setTextSize(17);
        styliserBoutonFlottant(arreter, Color.rgb(220,75,90), Color.rgb(105,30,48), Color.rgb(255,115,130));
        commandes.addView(arreter,
                new LinearLayout.LayoutParams(0, dp(38), 1));
        arreter.setOnClickListener(v -> arreterTravailDepuisPanneau());
        Button liberer = new Button(this);
        liberer.setText("Libérer");
        liberer.setContentDescription("Libérer la tâche réservée");
        liberer.setTextSize(11);
        styliserBoutonFlottant(liberer, Color.rgb(145,100,220), Color.rgb(65,43,125), Color.rgb(190,145,255));
        commandes.addView(liberer,
                new LinearLayout.LayoutParams(0, dp(38), 1));
        liberer.setOnClickListener(v -> libererTacheDepuisPanneau());


        panneau.addView(commandes);

        titre.setOnTouchListener(new View.OnTouchListener() {
            private int departX, departY;
            private float toucherX, toucherY;

            @Override
            public boolean onTouch(View view, MotionEvent event) {
                if (event.getAction() == MotionEvent.ACTION_DOWN) {
                    departX = params.x;
                    departY = params.y;
                    toucherX = event.getRawX();
                    toucherY = event.getRawY();
                    return true;
                }
                if (event.getAction() == MotionEvent.ACTION_MOVE) {
                    params.x = departX + (int) (event.getRawX() - toucherX);
                    params.y = departY + (int) (event.getRawY() - toucherY);
                    if (panneauFlottant != null) {
                        fenetreFlottante.updateViewLayout(panneauFlottant, params);
                    }
                    return true;
                }
                if (event.getAction() == MotionEvent.ACTION_UP) {
                    memoriserTaillePanneau(params);
                    return true;
                }
                return false;
            }
        });

        poignee.setOnTouchListener(new View.OnTouchListener() {
            private int departW, departH;
            private float toucherX, toucherY;

            @Override
            public boolean onTouch(View view, MotionEvent event) {
                if (event.getAction() == MotionEvent.ACTION_DOWN) {
                    departW = params.width;
                    departH = params.height;
                    toucherX = event.getRawX();
                    toucherY = event.getRawY();
                    return true;
                }
                if (event.getAction() == MotionEvent.ACTION_MOVE) {
                    int maxW = getResources().getDisplayMetrics().widthPixels - dp(20);
                    int maxH = getResources().getDisplayMetrics().heightPixels - dp(50);
                    params.width = Math.max(dp(260), Math.min(maxW,
                            departW - (int) (event.getRawX() - toucherX)));
                    params.height = Math.max(dp(190), Math.min(maxH,
                            departH + (int) (event.getRawY() - toucherY)));
                    if (panneauFlottant != null) {
                        fenetreFlottante.updateViewLayout(panneauFlottant, params);
                    }
                    return true;
                }
                if (event.getAction() == MotionEvent.ACTION_UP) {
                    memoriserTaillePanneau(params);
                    return true;
                }
                return false;
            }
        });

        pleinEcran.setOnClickListener(v -> {
            fermerPanneauFlottant();
            Intent intent = new Intent(MainActivity.this, MainActivity.class);
            intent.addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT);
            startActivity(intent);
        });

        fermer.setOnClickListener(v -> fermerPanneauFlottant());

        panneauFlottant = panneau;
        try {
            fenetreFlottante.addView(panneauFlottant, params);
            actualiserVoyantFollow();
            mettreAJourStatsFlottantes(
                    0, 0, 0, gainsFlottants, tacheEnCours, tacheEnAttente,
                    tacheEnAttente ? "⌛ VÉRIFICATION EN ATTENTE"
                            : tacheEnCours ? "📌 TÂCHE CONSERVÉE"
                            : "⏸ PAUSE LOCALE",
                    "");
        } catch (Exception e) {
            panneauFlottant = null;
            afficherErreur("Impossible d'afficher le panneau : " + e.getMessage());
        }
    }

    private void actualiserVoyantFollow() {
        final View voyant = flottantVoyantFollow;
        if (voyant == null || panneauFlottant == null) return;

        voyant.removeCallbacks(flottantVoyantRunnable);

        int color = Color.rgb(135, 140, 150);
        try {
            SharedPreferences prefs = getSharedPreferences("kps_access_diag", MODE_PRIVATE);
            long now = System.currentTimeMillis();
            long scanTime = prefs.getLong("scan_time", 0);
            long quettaTime = prefs.getLong("quetta_time", 0);
            String profile = prefs.getString("profile", "").trim();
            int state = prefs.getInt("button_state", 0);

            boolean recent = scanTime > 0 && quettaTime > 0
                    && now >= scanTime && now - scanTime < 10000
                    && now >= quettaTime && now - quettaTime < 10000
                    && "net.quetta.browser".equals(
                            prefs.getString("quetta_package", ""))
                    && !profile.isEmpty();

            if (recent && state == 2) {
                color = Color.rgb(45, 220, 105);
            } else if (recent && state == 1) {
                color = Color.rgb(245, 65, 75);
            }
        } catch (RuntimeException ignored) {
            color = Color.rgb(135, 140, 150);
        }

        GradientDrawable dot = new GradientDrawable();
        dot.setShape(GradientDrawable.OVAL);
        dot.setColor(color);
        dot.setStroke(dp(1), Color.rgb(225, 235, 245));
        voyant.setBackground(dot);

        if (flottantVoyantFollow == voyant && panneauFlottant != null) {
            voyant.postDelayed(flottantVoyantRunnable, 1000);
        }
    }

    private void fermerPanneauFlottant() {
        if (fenetreFlottante != null && panneauFlottant != null) {
            try {
                fenetreFlottante.removeView(panneauFlottant);
            } catch (Exception ignored) {
            }
            panneauFlottant = null;
            flottantStatut = null;
            flottantFaites = null;
            flottantConfirmees = null;
            flottantNonConfirmees = null;
            flottantDelai = null;
            detailsFlottants = null;
            basculeDetailsFlottants = null;
            delaiActifPrecedent = false;
            flottantMiniStats = null;
            flottantErreursTitre = null;
            flottantErreursConteneur = null;
            flottantGains = null;
            flottantDiagnosticRegistre = null;
            flottantDiagnosticTotal = null;
            flottantDiagnosticEtat = null;
            flottantAccessService = null;
            flottantAccessProfil = null;
            flottantAccessBouton = null;
            if (flottantVoyantFollow != null) {
                flottantVoyantFollow.removeCallbacks(flottantVoyantRunnable);
            }
            flottantVoyantFollow = null;
            graphiqueFlottant = null;
        }
    }

    @Override
    protected void onDestroy() {
        fermerPanneauFlottant();
        super.onDestroy();
    }

}
