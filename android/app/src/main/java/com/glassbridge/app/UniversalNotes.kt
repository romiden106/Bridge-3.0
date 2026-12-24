package com.glassbridge.app

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.platform.LocalContext
import android.widget.Toast
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

fun jsonIps(o: JSONObject): List<String> {
    val arr=o.optJSONArray("all_ips") ?: return emptyList()
    return (0 until arr.length()).map { arr.optString(it) }.filter(RouteSelector::validIp)
}

@Composable
fun UniversalNotes(host: SavedHost?) {
    val ctx=LocalContext.current
    val scope=rememberCoroutineScope()
    var text by remember(host?.id){mutableStateOf("")}
    var revision by remember(host?.id){mutableStateOf(0L)}
    var busy by remember {mutableStateOf(false)}
    GlassCard {
        Text("Private notes",color=Color.White,fontWeight=FontWeight.SemiBold,fontSize=14.sp)
        Text("Separate note for each paired phone. Save on either device.",color=Color(0x99CBD5E1),fontSize=11.sp)
        OutlinedTextField(value=text,onValueChange={text=it.take(20000)},modifier=Modifier.fillMaxWidth(),minLines=2,placeholder={Text("Your note…")})
        Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){
            OutlinedButton(enabled=host!=null&&!busy,onClick={
                val h=host ?: return@OutlinedButton; busy=true
                scope.launch {
                    val r=withContext(Dispatchers.IO){BridgeApi.getJson(h,"/api/notes")}
                    busy=false
                    if(r?.optBoolean("ok")==true){text=r.optString("text");revision=r.optLong("revision")}
                    else Toast.makeText(ctx,"Notes need clipboard permission",Toast.LENGTH_SHORT).show()
                }
            }){Text("Load")}
            Button(enabled=host!=null&&!busy,onClick={
                val h=host ?: return@Button; busy=true
                scope.launch {
                    val r=withContext(Dispatchers.IO){BridgeApi.postJson(h,"/api/notes",JSONObject().put("text",text).put("revision",revision))}
                    busy=false
                    if(r?.optBoolean("ok")==true){revision=r.optLong("revision");Toast.makeText(ctx,"Note saved",Toast.LENGTH_SHORT).show()}
                    else Toast.makeText(ctx,r?.optString("error") ?: "No connection",Toast.LENGTH_LONG).show()
                }
            }){Text("Save")}
        }
    }
}
