plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val vCode = (System.getenv("VERSION_CODE") ?: "2").toInt()
val vName = System.getenv("VERSION_NAME") ?: "1.0.1"
val baseUrl = System.getenv("BASE_URL") ?: "https://s.withpic.app"

android {
    namespace = "app.withpic.send"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.withpic.send"
        minSdk = 26
        targetSdk = 36
        versionCode = vCode
        versionName = vName
        buildConfigField("String", "BASE_URL", "\"$baseUrl\"")
    }

    val ksFile = System.getenv("KS_FILE")
    signingConfigs {
        create("release") {
            storeFile = ksFile?.let { file(it) }
            storePassword = System.getenv("KS_PASS")
            keyAlias = System.getenv("KS_ALIAS") ?: "sendpic"
            keyPassword = System.getenv("KS_KEY_PASS") ?: System.getenv("KS_PASS")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            isShrinkResources = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // 로컬·CI에서 KS_FILE 이 넘어오면 그 릴리스 키로 서명한다 (키는 절대 저장소에 넣지 않음).
            if (ksFile != null) signingConfig = signingConfigs.getByName("release")
        }
        debug {
            isMinifyEnabled = false
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    lint {
        abortOnError = true
        checkReleaseBuilds = true
        error += "NewApi"
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
}
