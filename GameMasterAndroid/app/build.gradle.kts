plugins {
    alias(libs.plugins.android.application)
}

android {
    namespace = "com.example.jarvis"
    compileSdk = 36
    defaultConfig {
        applicationId = "com.example.jarvis"
        minSdk = 24
        targetSdk = 36
        versionCode = 23
        versionName = "4.3"
    }

    // Ключ подписи — копия прежнего отладочного (release_key, вне сборки): новая версия ставится поверх старых без удаления
    val keyFile = rootProject.file("../release_key/android.keystore")
    signingConfigs {
        create("own") {
            storeFile = keyFile
            storePassword = "android"
            keyAlias = "androiddebugkey"
            keyPassword = "android"
        }
    }

    buildTypes {
        release {
            if (keyFile.exists()) signingConfig = signingConfigs.getByName("own")
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        aidl = false
        buildConfig = false
        shaders = false
    }
    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

kotlin {
    jvmToolchain(17)
}

dependencies {
    implementation(libs.androidx.core.ktx)
}
