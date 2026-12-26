package app.liora.selfhost.ui

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.navigation
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.ui.screen.DanmakuScreen
import app.liora.selfhost.ui.screen.HomePolicy
import app.liora.selfhost.ui.screen.LoginScreen
import app.liora.selfhost.ui.screen.LoginViewModel
import app.liora.selfhost.ui.screen.RecordsScreen
import app.liora.selfhost.ui.screen.ScriptScreen
import app.liora.selfhost.ui.screen.SelfCheckScreen
import app.liora.selfhost.ui.screen.SettingsScreen
import app.liora.selfhost.ui.screen.TaskEditorScreen
import app.liora.selfhost.ui.screen.TaskManageScreen
import app.liora.selfhost.ui.screen.TaskScreen
import app.liora.selfhost.ui.screen.TaskViewModel
import app.liora.selfhost.ui.screen.VoiceScreen
import app.liora.selfhost.ui.theme.AiliveTheme
import app.liora.selfhost.ui.theme.LioraIcons
import app.liora.selfhost.update.UpdateViewModel
import dagger.hilt.android.AndroidEntryPoint
import javax.inject.Inject

@AndroidEntryPoint
class MainActivity : ComponentActivity() {
    @Inject lateinit var tokenStore: TokenStore
    @Inject lateinit var liveManager: LiveManager

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { AiliveTheme { AppNav(tokenStore, liveManager) } }
    }
}

private data class NavItem(val route: String, val label: String, val icon: ImageVector)

private val navItems = listOf(
    NavItem("tasks", "首页", LioraIcons.Home),
    NavItem("scripts", "话术", LioraIcons.Book),
    NavItem("records", "记录", LioraIcons.Time),
    NavItem("settings", "我的", LioraIcons.Me),
)

private val mainRoutes = navItems.map { it.route }.toSet()

private const val AUTHED_GRAPH = "authed"

private sealed interface AuthGate {
    data object Loading : AuthGate
    data class Ready(val epoch: Long, val signedIn: Boolean) : AuthGate
}

@Composable
private fun AppNav(store: TokenStore, live: LiveManager) {
    // 等 DataStore 首帧给出身份修订号与令牌后再决定挂登录页还是已登录导航树，避免冷启动闪登录页或起始页卡死。
    val gate by produceState<AuthGate>(initialValue = AuthGate.Loading) {
        store.gate.collect { (epoch, signedIn) -> value = AuthGate.Ready(epoch, signedIn) }
    }
    when (val state = gate) {
        AuthGate.Loading -> Box(Modifier.fillMaxSize())
        is AuthGate.Ready -> key(state.epoch) {
            if (!state.signedIn) {
                // 登录页 VM 按身份修订号取新实例，退出/换服后不会残留上一轮的地址与错误。
                val loginVm: LoginViewModel = hiltViewModel(key = "login-${state.epoch}")
                LoginScreen(onLoggedIn = {}, vm = loginVm)
            } else {
                val rejected by store.rejectedEpoch.collectAsState()
                val session by live.session.collectAsState()
                LaunchedEffect(rejected, session.phase) {
                    if (rejected == state.epoch && !HomePolicy.isSessionActive(session.phase.name)) {
                        store.expire(state.epoch)
                    }
                }
                AuthedRoot(live)
            }
        }
    }
}

@Composable
private fun AuthedRoot(live: LiveManager) {
    val nav = rememberNavController()
    val backStack by nav.currentBackStackEntryAsState()
    val currentRoute = backStack?.destination?.route
    var scriptDetail by remember { mutableStateOf(false) }
    var authedOwner by remember { mutableStateOf<NavBackStackEntry?>(null) }

    LaunchedEffect(nav, currentRoute) {
        if (authedOwner == null) {
            authedOwner = runCatching { nav.getBackStackEntry(AUTHED_GRAPH) }.getOrNull()
        }
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        // 交由各页面自行处理顶部状态栏/水滴屏安全区，让页面背景可以铺到屏幕最顶端。
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        bottomBar = {
            if (currentRoute != null && currentRoute in mainRoutes && !(currentRoute == "scripts" && scriptDetail)) {
                LioraBottomBar(
                    currentRoute = currentRoute,
                    onSelect = { route ->
                        if (currentRoute != route) {
                            nav.navigate(route) {
                                popUpTo(nav.graph.findStartDestination().id) { saveState = true }
                                launchSingleTop = true
                                restoreState = true
                            }
                        }
                    },
                )
            }
        },
    ) { padding ->
        NavHost(
            navController = nav,
            startDestination = AUTHED_GRAPH,
            modifier = Modifier.padding(padding)
                .consumeWindowInsets(padding)
                .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal)),
        ) {
            navigation(startDestination = "tasks", route = AUTHED_GRAPH) {
                composable("tasks") { entry ->
                    val taskVm: TaskViewModel = hiltViewModel(authedEntry(nav, entry))
                    TaskScreen(
                        vm = taskVm,
                        onOpenManage = {
                            taskVm.clearOperationError()
                            nav.navigate("manage")
                        },
                        onNewTask = {
                            if (taskVm.openCreateForm()) nav.navigate("editor")
                        },
                        onEditTask = { id ->
                            taskVm.clearOperationError()
                            nav.navigate("editor?taskId=$id")
                        },
                        onOpenSelfCheck = { nav.navigate("self-check") },
                        onOpenDanmaku = { id -> nav.navigate("danmaku?taskId=${id ?: ""}") },
                    )
                }
                composable("scripts") { ScriptScreen(onDetail = { scriptDetail = it }) }
                composable("records") { RecordsScreen() }
                composable("settings") { entry ->
                    val updates: UpdateViewModel = hiltViewModel(authedEntry(nav, entry))
                    SettingsScreen(
                        onManageVoices = { nav.navigate("voices") },
                        onOpenSelfCheck = { nav.navigate("self-check") },
                        updates = updates,
                    )
                }
                composable("manage") { entry ->
                    val taskVm: TaskViewModel = hiltViewModel(authedEntry(nav, entry))
                    TaskManageScreen(
                        vm = taskVm,
                        onBack = {
                            taskVm.clearOperationError()
                            nav.popBackStack()
                        },
                        onNewTask = {
                            taskVm.clearOperationError()
                            if (taskVm.openCreateForm()) nav.navigate("editor")
                        },
                        onOpenDraft = { id ->
                            if (taskVm.openDraft(id)) nav.navigate("editor")
                        },
                        onEditTask = { id ->
                            taskVm.clearOperationError()
                            nav.navigate("editor?taskId=$id")
                        },
                    )
                }
                composable(
                    route = "editor?taskId={taskId}",
                    arguments = listOf(navArgument("taskId") { type = NavType.StringType; defaultValue = "" }),
                ) { entry ->
                    val taskVm: TaskViewModel = hiltViewModel(authedEntry(nav, entry))
                    val taskId = entry.arguments?.getString("taskId")?.toIntOrNull()
                    TaskEditorScreen(
                        vm = taskVm,
                        taskId = taskId,
                        onBack = { nav.popBackStack() },
                        onSaved = {
                            // 新建保存后统一回任务管理：从首页进入时用 manage 替换编辑页，从管理页进入时退栈。
                            if (nav.previousBackStackEntry?.destination?.route == "manage") {
                                nav.popBackStack()
                            } else {
                                nav.navigate("manage") {
                                    popUpTo("tasks")
                                    launchSingleTop = true
                                }
                            }
                        },
                        onOpenManage = {
                            if (nav.previousBackStackEntry?.destination?.route == "manage") {
                                nav.popBackStack()
                            } else {
                                nav.navigate("manage") {
                                    popUpTo("tasks")
                                    launchSingleTop = true
                                }
                            }
                        },
                    )
                }
                composable(
                    route = "danmaku?taskId={taskId}",
                    arguments = listOf(navArgument("taskId") { type = NavType.StringType; defaultValue = "" }),
                ) {
                    DanmakuScreen(onBack = { nav.popBackStack() })
                }
                composable("voices") { entry ->
                    val taskVm: TaskViewModel = hiltViewModel(authedEntry(nav, entry))
                    VoiceScreen(
                        onBack = { nav.popBackStack() },
                        onVoicesChanged = taskVm::refreshAfterVoiceChange,
                    )
                }
                composable("self-check") {
                    SelfCheckScreen(
                        onBack = { nav.popBackStack() },
                    )
                }
            }
        }
    }

    authedOwner?.let { owner ->
        val updates: UpdateViewModel = hiltViewModel(owner)
        UpdateInstallHost(updates = updates, live = live)
    }
}

@Composable
private fun LioraBottomBar(currentRoute: String, onSelect: (String) -> Unit) {
    val scheme = MaterialTheme.colorScheme
    Surface(
        color = scheme.surfaceContainerLow,
        contentColor = scheme.onSurfaceVariant,
        tonalElevation = 0.dp,
        shadowElevation = 0.dp,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.displayCutout)
                    .only(WindowInsetsSides.Horizontal + WindowInsetsSides.Bottom))
                .height(64.dp)
                .padding(horizontal = 10.dp)
                .selectableGroup(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            navItems.forEach { item ->
                val selected = currentRoute == item.route
                val tint = if (selected) scheme.primary else scheme.onSurfaceVariant
                Column(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight()
                        .selectable(
                            selected = selected,
                            onClick = { onSelect(item.route) },
                            role = Role.Tab,
                        ),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = androidx.compose.foundation.layout.Arrangement.Center,
                ) {
                    Box(
                        modifier = Modifier
                            .height(28.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            item.icon,
                            contentDescription = null,
                            tint = tint,
                            modifier = Modifier.size(23.dp),
                        )
                    }
                    Spacer(Modifier.height(2.dp))
                    Text(
                        item.label,
                        color = tint,
                        fontSize = 12.sp,
                        lineHeight = 16.sp,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                    )
                }
            }
        }
    }
}

@Composable
private fun UpdateInstallHost(updates: UpdateViewModel, live: LiveManager) {
    val context = LocalContext.current
    val update by updates.state.collectAsState()
    val session by live.session.collectAsState()
    val sessionActive = session.taskId > 0 && session.status != "stopped" && session.status != "idle" &&
        HomePolicy.isSessionActive(session.phase.name)

    LaunchedEffect(update.launchIntent, sessionActive) {
        val intent = update.launchIntent ?: return@LaunchedEffect
        if (update.launchIsInstall && sessionActive) {
            updates.deferInstall()
        } else {
            val isInstall = update.launchIsInstall
            val launched = runCatching { context.startActivity(intent) }
            updates.consumeIntent()
            if (launched.isFailure) {
                updates.reportLaunchFailure(isInstall)
            } else {
                updates.refreshEnvironment()
            }
        }
    }
    LifecycleResumeEffect(Unit) {
        updates.refreshEnvironment()
        onPauseOrDispose {}
    }
}

@Composable
private fun authedEntry(nav: NavHostController, entry: NavBackStackEntry) =
    remember(entry) { nav.getBackStackEntry(AUTHED_GRAPH) }
