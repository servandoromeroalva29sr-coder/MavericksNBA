package com.mavericks.matchcenter;

import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

/**
 * Punto de entrada Android de MAVERICKS Match Center.
 *
 * La web se sirve desde ../web (configurado en capacitor.config.json).
 * El backend HTTP vive en la máquina anfitriona (127.0.0.1:8765 por defecto
 * o IP/túnel configurada en la UI). No hay login ni registro: el acceso es
 * directo. Las mutaciones (POST /api/reanalyze) requieren MAVERICKS_TOKEN
 * configurado en el servidor y se envían con X-Auth-Token.
 */
public class MainActivity extends BridgeActivity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
    }
}
