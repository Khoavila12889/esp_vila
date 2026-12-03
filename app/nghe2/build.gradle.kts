plugins {
    id("com.android.application")
    kotlin("android")
}

android {
    namespace = "vn.goldenfarm.nghe2"
    compileSdk = 35
    buildToolsVersion = "35.0.1"

    defaultConfig {
        applicationId = "vn.goldenfarm.nghe2"
        minSdk = 26
        targetSdk = 35
        versionCode = 24
        versionName = "2.0.0"
    }

    signingConfigs {
        create("release") {
            storeFile = file(System.getenv("NGHE_KEYSTORE") ?: "missing.jks")
            storePassword = System.getenv("NGHE_STORE_PW") ?: ""
            keyAlias = "nghepanel"
            keyPassword = System.getenv("NGHE_KEY_PW") ?: ""
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}
