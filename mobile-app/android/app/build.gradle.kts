plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Copy local mkcert root CA at build time if missing (kept gitignored)
val copyMkcertCa = tasks.register("copyMkcertCa") {
    val dest = file("src/main/res/raw/callhelper_root_ca.pem")
    outputs.file(dest)
    doLast {
        if (!dest.exists()) {
            dest.parentFile.mkdirs()
            val proc = ProcessBuilder("mkcert", "-CAROOT").start()
            val caRoot = proc.inputStream.bufferedReader().readText().trim()
            proc.waitFor()
            val src = file("$caRoot/rootCA.pem")
            if (src.exists()) {
                src.copyTo(dest, overwrite = true)
            } else {
                // Keep placeholder comment so resource compilation works in CI without mkcert
                dest.writeText("# Run mkcert -install locally to trust Call_Helper dev TLS\n")
            }
        }
    }
}

tasks.named("preBuild") {
    dependsOn(copyMkcertCa)
}

android {
    namespace = "com.callhelper.wifiphone"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.callhelper.wifiphone"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "0.10.0-lab"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
        debug {
            isDebuggable = true
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2025.02.00")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.core:core-ktx:1.15.0")

    // Jetpack Core-Telecom for native Android VoIP & lock-screen call registration
    implementation("androidx.core:core-telecom:1.1.0")

    // Maintained Maven Central WebRTC SDK (DTLS-SRTP + Opus audio)
    implementation("io.github.webrtc-sdk:android:150.7871.10")

    // OkHttp for HTTPS control-api & SIP-over-WebSocket (RFC 7118)
    implementation("com.squareup.okhttp3:okhttp:4.12.0")

    // Kotlin Coroutines
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.1")

    // Note: Firebase Spark FCM data-only wake-up is kept as a zero-dependency hook interface
    // so the ₹0 local lab APK builds cleanly without google-services.json.
}
