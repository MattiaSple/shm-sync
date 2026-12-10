// =====================================================================
//  SHM-Sync gateway — CREDENZIALI
//  Compilate voi questo file. NON condividetelo e non mandatelo in chat.
// =====================================================================
#pragma once

// ---------- Rete Wi-Fi (casa o hotspot del telefono) ----------
#define SECRET_SSID "nome-della-rete"
#define SECRET_PASS "password-della-rete"

// ---------- Broker MQTT (EMQX nel cloud) ----------
// Il gateway si collega sempre cifrato (TLS, porta 8883), con utente e password.
#define SECRET_MQTT_HOST "xxxxxxxx.ala.eu-central-1.emqxsl.com"   // Address nella Deployment Overview
#define SECRET_MQTT_PORT 8883
#define SECRET_MQTT_USER "shm-gateway"
#define SECRET_MQTT_PASS "password dell'utente shm-gateway"       // niente virgolette e niente barre rovesciate
