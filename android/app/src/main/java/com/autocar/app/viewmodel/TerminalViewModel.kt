package com.autocar.app.viewmodel

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.autocar.app.data.settings.SettingsStore
import com.autocar.app.data.ssh.SshManager
import com.autocar.app.data.ssh.SshProcess
import com.autocar.app.data.ssh.SshShell
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.takeWhile
import kotlinx.coroutines.launch

enum class ProcessId { API_SERVER, UNIVERSAL_RECEIVER }

enum class ProcessState { STOPPED, STARTING, RUNNING, STOPPING, ERROR }

data class ProcessStatus(
    val state: ProcessState = ProcessState.STOPPED,
    val lines: List<String> = emptyList(),
    val error: String? = null,
)

data class TerminalUiState(
    val sshConnected: Boolean = false,
    val connecting: Boolean = false,
    val connectionError: String? = null,
    val api: ProcessStatus = ProcessStatus(),
    val receiver: ProcessStatus = ProcessStatus(),
)

class TerminalViewModel(app: Application) : AndroidViewModel(app) {

    private val store = SettingsStore(app)
    private val sshManager = SshManager()

    private val _state = MutableStateFlow(TerminalUiState())
    val state: StateFlow<TerminalUiState> = _state.asStateFlow()

    private var apiProcess: SshProcess? = null
    private var receiverProcess: SshProcess? = null
    private var apiJob: Job? = null
    private var receiverJob: Job? = null
    private var healthJob: Job? = null

    // Interactive shell
    private var shell: SshShell? = null
    private var shellJob: Job? = null

    private val _shellLines = MutableStateFlow<List<String>>(emptyList())
    val shellLines: StateFlow<List<String>> = _shellLines.asStateFlow()

    private val _shellOpen = MutableStateFlow(false)
    val shellOpen: StateFlow<Boolean> = _shellOpen.asStateFlow()

    companion object {
        private const val MAX_LINES = 500
        private const val WORK_DIR = "/home/jamesortiz17/AutoCar"
        private const val API_CMD = "cd $WORK_DIR && python -m api"
        private const val RECEIVER_CMD = "cd $WORK_DIR && python robot/universal_receiver.py"
        private const val KILL_API = "pkill -f 'python -m api' 2>/dev/null; sleep 0.5"
        private const val KILL_RECEIVER = "pkill -f 'universal_receiver' 2>/dev/null; sleep 0.5"
    }

    fun connectSsh() = viewModelScope.launch(Dispatchers.IO) {
        _state.value = _state.value.copy(connecting = true, connectionError = null)
        try {
            val host = store.host.first()
            val username = store.sshUsername.first()
            val password = store.sshPassword.first()
            sshManager.connect(host, username, password)
            _state.value = _state.value.copy(sshConnected = true, connecting = false)
            startHealthCheck()
        } catch (e: Exception) {
            _state.value = _state.value.copy(
                sshConnected = false,
                connecting = false,
                connectionError = e.message ?: "SSH connection failed",
            )
        }
    }

    fun disconnectSsh() {
        healthJob?.cancel()
        healthJob = null
        closeShell()
        stopProcess(ProcessId.API_SERVER)
        stopProcess(ProcessId.UNIVERSAL_RECEIVER)
        sshManager.disconnect()
        _state.value = _state.value.copy(sshConnected = false)
    }

    private fun startHealthCheck() {
        healthJob?.cancel()
        healthJob = viewModelScope.launch(Dispatchers.IO) {
            var failures = 0
            while (true) {
                delay(3000)
                if (!sshManager.isAlive()) {
                    failures++
                    if (failures >= 3) {
                        apiProcess = null
                        receiverProcess = null
                        apiJob?.cancel()
                        receiverJob?.cancel()
                        apiJob = null
                        receiverJob = null
                        sshManager.disconnect()
                        _state.value = TerminalUiState(
                            connectionError = "Connection lost",
                        )
                        break
                    }
                } else {
                    failures = 0
                }
            }
        }
    }

    fun startProcess(id: ProcessId) {
        val killCmd = when (id) {
            ProcessId.API_SERVER -> KILL_API
            ProcessId.UNIVERSAL_RECEIVER -> KILL_RECEIVER
        }
        val cmd = when (id) {
            ProcessId.API_SERVER -> API_CMD
            ProcessId.UNIVERSAL_RECEIVER -> RECEIVER_CMD
        }
        updateProcess(id) { it.copy(state = ProcessState.STARTING, lines = emptyList(), error = null) }

        val job = viewModelScope.launch(Dispatchers.IO) {
            try {
                // Kill any leftover process from a previous session
                try {
                    val kill = sshManager.execStreaming("$killCmd; echo __DONE__")
                    kill.output.takeWhile { !it.contains("__DONE__") }.collect {}
                    kill.stop()
                } catch (_: Exception) {}

                val process = sshManager.execStreaming(cmd)
                when (id) {
                    ProcessId.API_SERVER -> apiProcess = process
                    ProcessId.UNIVERSAL_RECEIVER -> receiverProcess = process
                }
                updateProcess(id) { it.copy(state = ProcessState.RUNNING) }

                process.output.collect { line ->
                    updateProcess(id) { status ->
                        val newLines = (status.lines + line).takeLast(MAX_LINES)
                        status.copy(lines = newLines)
                    }
                }
                updateProcess(id) { it.copy(state = ProcessState.STOPPED) }
            } catch (e: Exception) {
                updateProcess(id) { it.copy(state = ProcessState.ERROR, error = e.message) }
            }
        }

        when (id) {
            ProcessId.API_SERVER -> apiJob = job
            ProcessId.UNIVERSAL_RECEIVER -> receiverJob = job
        }
    }

    fun stopProcess(id: ProcessId) {
        updateProcess(id) { it.copy(state = ProcessState.STOPPING) }
        viewModelScope.launch(Dispatchers.IO) {
            when (id) {
                ProcessId.API_SERVER -> {
                    apiProcess?.stop()
                    apiJob?.cancel()
                    apiProcess = null
                }
                ProcessId.UNIVERSAL_RECEIVER -> {
                    receiverProcess?.stop()
                    receiverJob?.cancel()
                    receiverProcess = null
                }
            }
            // Kill the remote process in case the PTY close didn't stop it
            val killCmd = when (id) {
                ProcessId.API_SERVER -> KILL_API
                ProcessId.UNIVERSAL_RECEIVER -> KILL_RECEIVER
            }
            try {
                val kill = sshManager.execStreaming("$killCmd; echo __DONE__")
                kill.output.takeWhile { !it.contains("__DONE__") }.collect {}
                kill.stop()
            } catch (_: Exception) {}
            updateProcess(id) { it.copy(state = ProcessState.STOPPED) }
        }
    }

    fun openShell() {
        if (_shellOpen.value) return
        viewModelScope.launch(Dispatchers.IO) {
            try {
                val s = sshManager.startShell()
                shell = s
                _shellOpen.value = true
                _shellLines.value = emptyList()
                shellJob = viewModelScope.launch(Dispatchers.IO) {
                    s.output.collect { line ->
                        _shellLines.value = (_shellLines.value + line).takeLast(MAX_LINES)
                    }
                    _shellOpen.value = false
                }
            } catch (e: Exception) {
                _shellLines.value = listOf("[error] ${e.message}")
                _shellOpen.value = false
            }
        }
    }

    fun sendToShell(command: String) {
        val s = shell ?: return
        viewModelScope.launch(Dispatchers.IO) {
            s.write(command)
        }
    }

    fun closeShell() {
        shellJob?.cancel()
        shellJob = null
        shell?.close()
        shell = null
        _shellOpen.value = false
    }

    fun clearShell() {
        _shellLines.value = emptyList()
    }

    fun clearLog(id: ProcessId) {
        updateProcess(id) { it.copy(lines = emptyList()) }
    }

    private val _gitPullOutput = MutableStateFlow<List<String>>(emptyList())
    val gitPullOutput: StateFlow<List<String>> = _gitPullOutput.asStateFlow()

    private val _gitPullRunning = MutableStateFlow(false)
    val gitPullRunning: StateFlow<Boolean> = _gitPullRunning.asStateFlow()

    fun runGitPull() = viewModelScope.launch(Dispatchers.IO) {
        if (_gitPullRunning.value) return@launch
        _gitPullRunning.value = true
        _gitPullOutput.value = listOf("$ git pull")
        var process: com.autocar.app.data.ssh.SshProcess? = null
        try {
            process = sshManager.execStreaming("cd $WORK_DIR && git pull; echo __DONE__")
            process.output.takeWhile { !it.contains("__DONE__") }.collect { line ->
                _gitPullOutput.value = (_gitPullOutput.value + line).takeLast(50)
            }
        } catch (e: Exception) {
            _gitPullOutput.value = _gitPullOutput.value + "[error] ${e.message}"
        } finally {
            process?.stop()
            _gitPullRunning.value = false
        }
    }

    private fun updateProcess(id: ProcessId, update: (ProcessStatus) -> ProcessStatus) {
        _state.value = when (id) {
            ProcessId.API_SERVER -> _state.value.copy(api = update(_state.value.api))
            ProcessId.UNIVERSAL_RECEIVER -> _state.value.copy(receiver = update(_state.value.receiver))
        }
    }

    override fun onCleared() {
        healthJob?.cancel()
        closeShell()
        apiProcess?.stop()
        receiverProcess?.stop()
        apiJob?.cancel()
        receiverJob?.cancel()
        sshManager.disconnect()
        super.onCleared()
    }
}
