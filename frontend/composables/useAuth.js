/**
 * 认证状态组合式函数 (Composable)
 * 提供登录状态管理和认证操作
 */
(function () {
  function useAuth() {
    // ========== 响应式状态 ==========
    var user = Vue.reactive({
      studentId: null,
      isAdmin: false,
      name: ''
    });

    var loading = Vue.ref(true);
    var error = Vue.ref(null);

    // ========== 认证状态缓存（供路由守卫复用） ==========
    // 路由守卫每次导航都请求 /auth/status 会产生不必要的网络往返；
    // 这里在 TTL 内复用内存状态。login/adminLogin/logout 成功时会刷新
    // 缓存标记，保证登录/登出后首次导航立即读到最新状态。
    var _authCacheTs = 0;
    var AUTH_CACHE_TTL = 60 * 1000; // 60 秒

    function _touchAuthCache() {
      _authCacheTs = Date.now();
    }

    /**
     * 认证状态缓存是否仍然新鲜（TTL 内视为新鲜，可跳过 /auth/status 请求）
     * @returns {boolean}
     */
    function isAuthCacheFresh() {
      return Date.now() - _authCacheTs < AUTH_CACHE_TTL;
    }

    // ========== 方法 ==========

    /**
     * 检查当前登录状态
     * 调用 /api/auth/status 接口验证会话
     */
    async function checkAuth() {
      loading.value = true;
      error.value = null;

      try {
        // apiClient 由 client.js 在 axios 异步加载完成后才挂载；启动期
        // 首次 checkAuth（路由守卫）可能早于就绪 → window.apiClient.get
        // TypeError 被吞 → 误判未登录且被 60s 缓存（SPA 停在登录页）。
        // 先等待就绪信号；10 秒超时兜底，避免 axios 完全加载失败时
        // 永久挂起（超时后走下方异常分支，行为与旧版一致）。
        if (window.apiClientReady) {
          await Promise.race([
            window.apiClientReady,
            new Promise(function (resolve) { setTimeout(resolve, 10000); })
          ]);
        }
        var response = await window.authAPI.status();
        var data = response.data;

        if (data && data.success) {
          user.studentId = data.data ? data.data.student_id || null : null;
          user.isAdmin = data.data ? !!data.data.is_admin : false;
          user.name = data.data ? data.data.name || '' : '';
          // 服务器明确响应：结果可信，可进缓存
          _touchAuthCache();
        } else {
          resetUser();
          _touchAuthCache();
        }
      } catch (e) {
        // 未登录或网络异常
        resetUser();
        // 客户端异常（apiClient 未就绪/网络中断）不刷新缓存：
        // 让路由守卫在下次导航时重试，避免错误状态被缓存 60 秒
      } finally {
        loading.value = false;
      }
    }

    /**
     * 重置用户状态
     */
    function resetUser() {
      user.studentId = null;
      user.isAdmin = false;
      user.name = '';
    }

    /**
     * 学生登录
     * @param {Object} credentials - { student_number?, name?, password }
     * @returns {Promise<Object>} 登录结果
     */
    async function login(credentials) {
      error.value = null;

      try {
        var response = await window.authAPI.login(credentials);
        var data = response.data;

        if (data && data.success) {
          user.studentId = data.data ? data.data.student_id || null : null;
          user.name = data.data ? data.data.name || '' : '';
          user.isAdmin = false;
        }

        _touchAuthCache();
        return data;
      } catch (e) {
        var errMsg = '登录失败，请重试';
        if (e.response && e.response.data && e.response.data.message) {
          errMsg = e.response.data.message;
        }
        error.value = errMsg;
        throw e;
      }
    }

    /**
     * 管理员登录
     * @param {string} username - 用户名
     * @param {string} password - 密码
     * @returns {Promise<Object>} 登录结果
     */
    async function adminLogin(username, password) {
      error.value = null;

      try {
        var response = await window.authAPI.adminLogin({
          username: username,
          password: password
        });
        var data = response.data;

        if (data && data.success) {
          user.studentId = null;
          user.name = data.data ? data.data.username || username : username;
          user.isAdmin = true;
        }

        _touchAuthCache();
        return data;
      } catch (e) {
        var errMsg = '登录失败，请检查用户名和密码';
        if (e.response && e.response.data && e.response.data.message) {
          errMsg = e.response.data.message;
        }
        error.value = errMsg;
        throw e;
      }
    }

    /**
     * 退出登录
     * @returns {Promise<Object>}
     */
    async function logout() {
      error.value = null;

      try {
        var response = await window.authAPI.logout();
        var data = response.data;
        resetUser();
        _touchAuthCache();
        return data;
      } catch (e) {
        resetUser();
        _touchAuthCache();
        throw e;
      }
    }

    /**
     * 判断当前用户是否已登录
     * @returns {boolean}
     */
    function isAuthenticated() {
      return !!(user.studentId || user.isAdmin);
    }

    /**
     * 获取当前用户角色
     * @returns {string} 'student' | 'admin' | 'guest'
     */
    function getUserRole() {
      if (user.isAdmin) return 'admin';
      if (user.studentId) return 'student';
      return 'guest';
    }

    return {
      user: user,
      loading: loading,
      error: error,
      checkAuth: checkAuth,
      login: login,
      adminLogin: adminLogin,
      logout: logout,
      resetUser: resetUser,
      isAuthenticated: isAuthenticated,
      getUserRole: getUserRole,
      isAuthCacheFresh: isAuthCacheFresh
    };
  }

  // 暴露到全局
  window.useAuth = useAuth;
})();
