import QtQuick
import qs.Ui
import qs.Commons
import qs.Commons as Commons

BarWidget {
  id: root
  moduleName: "kokorotts.speech"

  // The speech server listens on localhost only. The port follows
  // kokorotts_config.json by default; override it per widget with
  // `omarchy bar set kokorotts.speech port <n>`.
  readonly property int port: {
    var value = Number(root.setting("port", 8082))
    return isFinite(value) && value >= 1 && value <= 65535 ? Math.floor(value) : 8082
  }

  property bool popupOpen: false
  property bool statusKnown: false
  property bool serverPlaying: false
  property bool serverPaused: false
  property int pollMisses: 0
  property int pollFailures: 0
  property bool requestInFlight: false

  // Voice list is fetched on demand when the card opens (and again once the
  // server becomes reachable), never on an idle timer.
  property var voices: []
  property bool voicesRequestInFlight: false
  property string selectedVoice: root.setting("voice", "")

  readonly property bool isSpeaking: statusKnown && serverPlaying
  readonly property bool isPaused: isSpeaking && serverPaused
  readonly property bool unavailable: popupOpen && !statusKnown && pollFailures >= 2

  readonly property string glyph: root.isPaused ? "󰏤" : (root.isSpeaking ? "󰕾" : "󰓃")
  readonly property string statusText: {
    if (root.unavailable) return strings.t("status.unavailable")
    if (!root.statusKnown) return strings.t("status.checking")
    if (root.isPaused) return strings.t("status.paused")
    if (root.isSpeaking) return strings.t("status.speaking")
    return strings.t("status.idle")
  }
  readonly property string tooltipText: {
    if (root.isPaused) return strings.t("widget.tooltipPaused")
    if (root.isSpeaking) return strings.t("widget.tooltipSpeaking")
    if (root.unavailable) return strings.t("status.unavailable")
    return strings.t("widget.tooltip")
  }

  implicitWidth: mark.implicitWidth
  implicitHeight: barSize

  Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  function close() { root.popupOpen = false }

  function fetchVoices() {
    if (root.voicesRequestInFlight) return
    root.voicesRequestInFlight = true
    var xhr = new XMLHttpRequest()
    xhr.open("GET", "http://127.0.0.1:" + root.port + "/voices")
    xhr.timeout = 1500
    xhr.onreadystatechange = function() {
      if (xhr.readyState !== XMLHttpRequest.DONE) return
      root.voicesRequestInFlight = false
      if (xhr.status !== 200) return
      var data
      try {
        data = JSON.parse(String(xhr.responseText || ""))
      } catch (error) {
        return
      }
      var list = data && Array.isArray(data.voices) ? data.voices : []
      list = list.filter(function(name) {
        return typeof name === "string" && /\.pt$/i.test(name)
      })
      if (list.length === 0) return
      root.voices = list
      var fallback = data.default && list.indexOf(String(data.default)) >= 0
        ? String(data.default) : list[0]
      if (root.selectedVoice === "" || list.indexOf(root.selectedVoice) < 0)
        root.selectedVoice = fallback
    }
    xhr.send()
  }

  function selectVoice(name) {
    root.selectedVoice = name
    // Persist for the next shell session; the bar updates the widget settings
    // in place, so the change survives a restart without extra state files.
    root.bar.run("omarchy bar set kokorotts.speech voice " + Util.shellQuote(name))
  }

  function sayCommand(action) {
    var command = "kokorotts-say " + action
    if (root.selectedVoice !== "")
      command += " --voice " + Util.shellQuote(root.selectedVoice)
    return command
  }

  onPopupOpenChanged: {
    if (root.popupOpen) root.fetchVoices()
  }

  // The server may still be starting when the card opens (the first action
  // starts it); fetch the list as soon as status polling confirms it is up.
  onStatusKnownChanged: {
    if (root.statusKnown && root.popupOpen) root.fetchVoices()
  }

  function pollStatus() {
    if (root.requestInFlight) return
    root.requestInFlight = true
    var xhr = new XMLHttpRequest()
    xhr.open("GET", "http://127.0.0.1:" + root.port + "/status")
    xhr.timeout = 800
    xhr.onreadystatechange = function() {
      if (xhr.readyState !== XMLHttpRequest.DONE) return
      root.requestInFlight = false
      if (xhr.status !== 200) {
        root.pollFailed()
        return
      }
      var data
      try {
        data = JSON.parse(String(xhr.responseText || ""))
      } catch (error) {
        root.pollFailed()
        return
      }
      root.applyStatus(data)
    }
    xhr.send()
  }

  function applyStatus(data) {
    var playing = !!(data && data.playing === true)
    var paused = !!(data && data.paused === true)
    // Playback briefly reports not-playing between chunks, so a single
    // non-playing poll does not clear the active state.
    if (playing) {
      root.serverPlaying = true
      root.pollMisses = 0
    } else if (root.serverPlaying) {
      root.pollMisses += 1
      if (root.pollMisses >= 2) {
        root.serverPlaying = false
        root.pollMisses = 0
      }
    }
    root.serverPaused = paused
    root.statusKnown = true
    root.pollFailures = 0
  }

  function pollFailed() {
    root.pollFailures += 1
    if (root.pollFailures >= 2) {
      root.statusKnown = false
      root.serverPlaying = false
      root.serverPaused = false
      root.pollMisses = 0
    }
  }

  function runSay(action) {
    root.bar.run(root.sayCommand(action)
      + " || omarchy-notification-send 'Kokorotts' 'Could not start speech. Run install-omarchy.sh if the app is missing.'")
  }

  function readSelection() { root.runSay("speak --selection") }
  function readClipboard() { root.runSay("speak --clipboard") }
  function readScreenArea() {
    root.bar.run("omarchy-capture-text && " + root.sayCommand("speak --clipboard"))
  }

  function togglePause() {
    var wantsPause = !root.serverPaused
    root.bar.run(wantsPause ? "kokorotts-say pause" : "kokorotts-say resume")
    root.serverPaused = wantsPause
  }

  function stopSpeech() {
    root.bar.run("kokorotts-say stop")
    root.serverPlaying = false
    root.serverPaused = false
    root.pollMisses = 0
  }

  // Polls only while the popup is open or speech started from this widget
  // is known to be running; an idle widget starts no timer.
  Timer {
    id: statusTimer
    interval: 800
    repeat: true
    running: root.popupOpen || root.isSpeaking
    onRunningChanged: if (running) root.pollStatus()
    onTriggered: root.pollStatus()
  }

  WidgetButton {
    id: mark
    anchors.fill: parent
    bar: root.bar
    text: root.glyph
    tooltipText: root.tooltipText
    active: root.popupOpen || root.isSpeaking
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) root.stopSpeech()
      else if (mouseButton === Qt.LeftButton) root.popupOpen = !root.popupOpen
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(300))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      anchors.fill: parent
      spacing: Style.space(10)

      Text {
        textFormat: Text.PlainText
        text: strings.t("card.title")
        color: root.bar.foreground
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.subtitle
        font.bold: true
      }

      Text {
        textFormat: Text.PlainText
        text: root.statusText
        color: Qt.darker(root.bar.foreground, 1.3)
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.bodySmall
      }

      Text {
        textFormat: Text.PlainText
        visible: root.voices.length > 0
        text: strings.t("voice.label")
        color: Qt.darker(root.bar.foreground, 1.4)
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        visible: root.voices.length > 0
        width: column.width
        spacing: Style.space(6)

        Repeater {
          model: root.voices

          Button {
            required property string modelData
            text: modelData.replace(/\.pt$/i, "")
            active: root.selectedVoice === modelData
            foreground: root.bar.foreground
            horizontalPadding: Style.spacing.controlPaddingX
            verticalPadding: Style.spacing.controlPaddingY
            onClicked: root.selectVoice(modelData)
          }
        }
      }

      Row {
        anchors.horizontalCenter: parent.horizontalCenter
        spacing: Style.space(8)

        Button {
          text: strings.t("action.readSelection")
          foreground: root.bar.foreground
          horizontalPadding: Style.spacing.controlPaddingX
          verticalPadding: Style.spacing.controlPaddingY
          onClicked: root.readSelection()
        }

        Button {
          text: strings.t("action.readClipboard")
          foreground: root.bar.foreground
          horizontalPadding: Style.spacing.controlPaddingX
          verticalPadding: Style.spacing.controlPaddingY
          onClicked: root.readClipboard()
        }
      }

      Button {
        width: column.width
        text: strings.t("action.readScreen")
        foreground: root.bar.foreground
        horizontalPadding: Style.spacing.controlPaddingX
        verticalPadding: Style.spacing.controlPaddingY
        onClicked: root.readScreenArea()
      }

      Row {
        anchors.horizontalCenter: parent.horizontalCenter
        spacing: Style.space(8)

        Button {
          text: root.serverPaused ? strings.t("action.resume") : strings.t("action.pause")
          foreground: root.bar.foreground
          horizontalPadding: Style.spacing.controlPaddingX
          verticalPadding: Style.spacing.controlPaddingY
          enabled: root.isSpeaking
          opacity: enabled ? 1.0 : 0.4
          onClicked: root.togglePause()
        }

        Button {
          text: strings.t("action.stop")
          foreground: root.bar.foreground
          horizontalPadding: Style.spacing.controlPaddingX
          verticalPadding: Style.spacing.controlPaddingY
          enabled: root.isSpeaking
          opacity: enabled ? 1.0 : 0.4
          onClicked: root.stopSpeech()
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("card.hint")
        width: column.width
        wrapMode: Text.WordWrap
        color: Qt.darker(root.bar.foreground, 1.6)
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.caption
      }
    }
  }
}
