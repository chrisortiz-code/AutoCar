package com.autocar.app.viewmodel

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.autocar.app.data.settings.SettingsStore
import com.autocar.app.navigation.NavTab
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class SettingsViewModel(app: Application) : AndroidViewModel(app) {

    val store = SettingsStore(app)

    val host: StateFlow<String> = store.host
        .stateIn(viewModelScope, SharingStarted.Eagerly, SettingsStore.DEFAULT_HOST)

    val port: StateFlow<Int> = store.port
        .stateIn(viewModelScope, SharingStarted.Eagerly, SettingsStore.DEFAULT_PORT)

    val token: StateFlow<String> = store.token
        .stateIn(viewModelScope, SharingStarted.Eagerly, "")

    val baseUrl: StateFlow<String> = store.baseUrl
        .stateIn(viewModelScope, SharingStarted.Eagerly, "http://${SettingsStore.DEFAULT_HOST}:${SettingsStore.DEFAULT_PORT}/")

    val layoutMode: StateFlow<String> = store.layoutMode
        .stateIn(viewModelScope, SharingStarted.Eagerly, SettingsStore.DEFAULT_LAYOUT_MODE)

    private val _selectedTab = MutableStateFlow(NavTab.Sensors)
    val selectedTab: StateFlow<NavTab> = _selectedTab.asStateFlow()
    fun selectTab(tab: NavTab) { _selectedTab.value = tab }

    private val _connected = MutableStateFlow(false)
    val connected: StateFlow<Boolean> = _connected.asStateFlow()

    fun setHost(value: String) = viewModelScope.launch { store.setHost(value) }
    fun setPort(value: Int) = viewModelScope.launch { store.setPort(value) }
    fun setToken(value: String) = viewModelScope.launch { store.setToken(value) }
    fun setLayoutMode(value: String) = viewModelScope.launch { store.setLayoutMode(value) }

    val sshUsername: StateFlow<String> = store.sshUsername
        .stateIn(viewModelScope, SharingStarted.Eagerly, SettingsStore.DEFAULT_SSH_USERNAME)

    val sshPassword: StateFlow<String> = store.sshPassword
        .stateIn(viewModelScope, SharingStarted.Eagerly, SettingsStore.DEFAULT_SSH_PASSWORD)

    fun setSshUsername(value: String) = viewModelScope.launch { store.setSshUsername(value) }
    fun setSshPassword(value: String) = viewModelScope.launch { store.setSshPassword(value) }

    fun checkConnection() = viewModelScope.launch {
        try {
            val url = baseUrl.value
            _connected.value = withContext(Dispatchers.IO) {
                val client = okhttp3.OkHttpClient.Builder()
                    .connectTimeout(3, java.util.concurrent.TimeUnit.SECONDS)
                    .build()
                val request = okhttp3.Request.Builder().url(url).build()
                val response = client.newCall(request).execute()
                val success = response.isSuccessful
                response.close()
                success
            }
        } catch (_: Exception) {
            _connected.value = false
        }
    }
}
