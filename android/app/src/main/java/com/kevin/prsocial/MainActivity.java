package com.kevin.prsocial;

import android.app.Activity;
import android.graphics.PixelFormat;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.provider.Settings;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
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

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        webView = new WebView(this);
        webView.addJavascriptInterface(this, "Android");
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);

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

        if ("http".equalsIgnoreCase(scheme)
                || "https".equalsIgnoreCase(scheme)) {
            String host = uri.getHost();
            if (host != null) {
                host = host.toLowerCase();
                if (host.equals("instagram.com")
                        || host.endsWith(".instagram.com")) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, uri));
                        retourInstagram = true;
                        return true;
                    } catch (Exception e) {
                        return false;
                    }
                }
            }
            return false;
        }

        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
            return true;
        } catch (Exception e) {
            return false;
        }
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
            connection.setConnectTimeout(1000);
            connection.setReadTimeout(1000);
            connection.setRequestMethod("GET");
            return connection.getResponseCode() == 200;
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
                                "kara.bed",
                                "https://api.pr.social/api/v1",
                                html.getAbsolutePath()
                        );

                        module.callAttr("start_server");
                    } catch (Exception e) {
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
                            connection.setConnectTimeout(1000);
                            connection.setReadTimeout(1000);
                            connection.setRequestMethod("GET");

                            if (connection.getResponseCode() == 200) {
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
                                webView.loadUrl(SERVER_URL);
                            } else {
                                afficherErreur("Le serveur n'a pas démarré. Vérifie la configuration.");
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

    private void afficherErreur(final String message) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                Toast.makeText(MainActivity.this, message,
                        Toast.LENGTH_LONG).show();
            }
        });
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

    @android.webkit.JavascriptInterface
    public void activerModeFlottant() {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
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
            }
        });
    }

    private void afficherPanneauFlottant() {
        if (panneauFlottant != null) return;

        fenetreFlottante = (WindowManager) getSystemService(WINDOW_SERVICE);

        LinearLayout panneau = new LinearLayout(this);
        panneau.setOrientation(LinearLayout.VERTICAL);
        panneau.setPadding(18, 14, 18, 14);

        GradientDrawable fond = new GradientDrawable();
        fond.setColor(Color.rgb(25, 27, 42));
        fond.setCornerRadius(22);
        fond.setStroke(2, Color.rgb(112, 72, 232));
        panneau.setBackground(fond);

        TextView titre = new TextView(this);
        titre.setText("KEVIN PR SOCIAL");
        titre.setTextColor(Color.WHITE);
        titre.setTextSize(14);
        titre.setPadding(4, 4, 4, 10);
        panneau.addView(titre);

        TextView statut = new TextView(this);
        statut.setText("Panneau flottant actif");
        statut.setTextColor(Color.rgb(190, 190, 210));
        statut.setTextSize(12);
        statut.setPadding(4, 2, 4, 10);
        panneau.addView(statut);

        Button pleinEcran = new Button(this);
        pleinEcran.setText("PLEIN ÉCRAN");
        panneau.addView(pleinEcran);

        Button fermer = new Button(this);
        fermer.setText("FERMER");
        panneau.addView(fermer);

        final WindowManager.LayoutParams params =
                new WindowManager.LayoutParams(
                        WindowManager.LayoutParams.WRAP_CONTENT,
                        WindowManager.LayoutParams.WRAP_CONTENT,
                        Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                                ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                                : WindowManager.LayoutParams.TYPE_PHONE,
                        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
                        PixelFormat.TRANSLUCENT
                );

        params.gravity = Gravity.TOP | Gravity.START;
        params.x = 20;
        params.y = 120;

        titre.setOnTouchListener(new View.OnTouchListener() {
            private int departX, departY;
            private float toucherX, toucherY;

            @Override
            public boolean onTouch(View view, MotionEvent event) {
                switch (event.getAction()) {
                    case MotionEvent.ACTION_DOWN:
                        departX = params.x;
                        departY = params.y;
                        toucherX = event.getRawX();
                        toucherY = event.getRawY();
                        return true;
                    case MotionEvent.ACTION_MOVE:
                        params.x = departX + (int) (event.getRawX() - toucherX);
                        params.y = departY + (int) (event.getRawY() - toucherY);
                        if (panneauFlottant != null) {
                            fenetreFlottante.updateViewLayout(panneauFlottant, params);
                        }
                        return true;
                }
                return false;
            }
        });

        pleinEcran.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                fermerPanneauFlottant();
                Intent intent = new Intent(MainActivity.this, MainActivity.class);
                intent.addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT);
                startActivity(intent);
            }
        });

        fermer.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                fermerPanneauFlottant();
            }
        });

        panneauFlottant = panneau;
        try {
            fenetreFlottante.addView(panneauFlottant, params);
        } catch (Exception e) {
            panneauFlottant = null;
            afficherErreur("Impossible d'afficher le panneau : " + e.getMessage());
        }
    }

    private void fermerPanneauFlottant() {
        if (fenetreFlottante != null && panneauFlottant != null) {
            try {
                fenetreFlottante.removeView(panneauFlottant);
            } catch (Exception ignored) {
            }
            panneauFlottant = null;
        }
    }

    @Override
    protected void onDestroy() {
        fermerPanneauFlottant();
        super.onDestroy();
    }

}
