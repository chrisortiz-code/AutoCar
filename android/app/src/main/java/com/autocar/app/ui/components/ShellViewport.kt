package com.autocar.app.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Send
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.autocar.app.ui.theme.Gold
import com.autocar.app.ui.theme.GoldDark
import com.autocar.app.ui.theme.StatusGreen
import com.autocar.app.ui.theme.StatusRed
import com.autocar.app.viewmodel.TerminalViewModel

@Composable
fun ShellViewport(
    terminalVm: TerminalViewModel,
    modifier: Modifier = Modifier,
) {
    val termState by terminalVm.state.collectAsState()
    val shellOpen by terminalVm.shellOpen.collectAsState()
    val shellLines by terminalVm.shellLines.collectAsState()
    val listState = rememberLazyListState()
    var input by remember { mutableStateOf("") }

    LaunchedEffect(shellLines.size) {
        if (shellLines.isNotEmpty()) {
            listState.animateScrollToItem(shellLines.lastIndex)
        }
    }

    Column(modifier = modifier.fillMaxSize().padding(8.dp)) {
        // Connection / open shell bar
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column {
                Text(
                    text = if (shellOpen) "Shell Active" else if (termState.sshConnected) "SSH Connected" else "SSH Disconnected",
                    color = if (shellOpen) StatusGreen else if (termState.sshConnected) Gold else StatusRed,
                    style = MaterialTheme.typography.titleSmall,
                )
                if (!termState.sshConnected && termState.connectionError != null) {
                    Text(
                        text = termState.connectionError!!,
                        color = StatusRed.copy(alpha = 0.8f),
                        fontSize = 11.sp,
                    )
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (shellOpen) {
                    IconButton(onClick = { terminalVm.clearShell() }, modifier = Modifier.size(32.dp)) {
                        Icon(Icons.Default.Delete, "Clear", tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(18.dp))
                    }
                    Button(
                        onClick = { terminalVm.closeShell() },
                        colors = ButtonDefaults.buttonColors(containerColor = StatusRed),
                        modifier = Modifier.height(36.dp),
                    ) {
                        Text("Close", fontSize = 13.sp)
                    }
                } else if (termState.sshConnected) {
                    Button(
                        onClick = { terminalVm.openShell() },
                        colors = ButtonDefaults.buttonColors(containerColor = Gold),
                        modifier = Modifier.height(36.dp),
                    ) {
                        Text("Open Shell", color = GoldDark, fontSize = 13.sp)
                    }
                } else {
                    Button(
                        onClick = { terminalVm.connectSsh() },
                        enabled = !termState.connecting,
                        colors = ButtonDefaults.buttonColors(containerColor = Gold),
                        modifier = Modifier.height(36.dp),
                    ) {
                        if (termState.connecting) {
                            CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp, color = GoldDark)
                            Spacer(Modifier.width(6.dp))
                            Text("Connecting…", color = GoldDark, fontSize = 13.sp)
                        } else {
                            Text("Connect SSH", color = GoldDark, fontSize = 13.sp)
                        }
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))

        // Output area
        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .background(Color(0xFF1A1A2E))
                .padding(4.dp),
        ) {
            if (shellLines.isEmpty()) {
                Text(
                    text = if (shellOpen) "Shell ready — type a command below" else "Open a shell to get started",
                    color = Color.Gray,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(8.dp),
                )
            } else {
                LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize().horizontalScroll(rememberScrollState()),
                ) {
                    items(shellLines) { line ->
                        Text(
                            text = line,
                            color = if (line.startsWith("[error]")) StatusRed.copy(alpha = 0.9f) else Color(0xFFE0E0E0),
                            fontFamily = FontFamily.Monospace,
                            fontSize = 11.sp,
                            maxLines = 1,
                        )
                    }
                }
            }
        }

        // Input bar
        if (shellOpen) {
            Spacer(Modifier.height(4.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                OutlinedTextField(
                    value = input,
                    onValueChange = { input = it },
                    modifier = Modifier.weight(1f).height(52.dp),
                    placeholder = { Text("$ command", fontFamily = FontFamily.Monospace, fontSize = 13.sp) },
                    textStyle = MaterialTheme.typography.bodyMedium.copy(
                        fontFamily = FontFamily.Monospace,
                        fontSize = 13.sp,
                    ),
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(
                        onSend = {
                            if (input.isNotBlank()) {
                                terminalVm.sendToShell(input)
                                input = ""
                            }
                        },
                    ),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = Gold,
                        cursorColor = Gold,
                    ),
                )
                Spacer(Modifier.width(8.dp))
                IconButton(
                    onClick = {
                        if (input.isNotBlank()) {
                            terminalVm.sendToShell(input)
                            input = ""
                        }
                    },
                ) {
                    Icon(Icons.Default.Send, "Send", tint = Gold, modifier = Modifier.size(24.dp))
                }
            }
        }
    }
}
