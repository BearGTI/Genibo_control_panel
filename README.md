<img width="1220" height="1304" alt="1000202613" src="https://github.com/user-attachments/assets/5eae50b9-ba68-4a1e-b781-7a3ef67878cd" />
The reference I used to create my code:https://github.com/ojw5014/OpenJigWare

# Genibo_control_panel

You need to buy a Wi-Fi module for Pc and for Genibo (For Genibo it should be small and fit inside the case). Suitable chipsets:RT3070, rt2870, rt73 


Manager for Genibo
Here is a quick guide on how to set up a Wi-Fi Access Point for Genibo on Linux:

1. Find your Wi-Fi interface name

Run either of these commands in your terminal:

iw dev
nmcli device status

Look for a wifi interface named wlx... or wlan0 (in this example, wlx1c7ee5cc3458).

2. Create the hostapd config

Create /etc/hostapd/genibo.conf (configured for Genibo's legacy Wi-Fi module — 2.4 GHz 802.11g and WEP):

sudo mkdir -p /etc/hostapd
sudo tee /etc/hostapd/genibo.conf > /dev/null << 'EOF'
interface=wlx1c7ee5cc3458
driver=nl80211
ssid=dasa_genibo
hw_mode=g
channel=6
wpa=0
auth_algs=1
wep_default_key=0
wep_key0=1234567890
EOF

3. Create the startup script (~/start-genibo.sh)

This script detaches the adapter from NetworkManager, assigns the static IP 192.168.1.1, and starts the AP:
bash

cat << 'EOF' > ~/start-genibo.sh
#!/bin/bash
sudo nmcli dev set wlx1c7ee5cc3458 managed no
sudo ip addr flush dev wlx1c7ee5cc3458
sudo ip addr add 192.168.1.1/24 dev wlx1c7ee5cc3458
sudo hostapd /etc/hostapd/genibo.conf
EOF
chmod +x ~/start-genibo.sh

4. Start the Access Point

Run:

~/start-genibo.sh

(To hand the Wi-Fi adapter back to NetworkManager when you're done: sudo nmcli dev set wlx1c7ee5cc3458 managed yes.)

# Configuring the Wlan File

Insert the Genibo sd card into your computer, locate the wlan folder, and then edit the config to match the following values:

#Network On/Off
WLAN_ON=YES

#Access Identification
AUTH_ID=GENIBO
AUTH_PASSWORD=NONE

#DHCP mode=YES, static ip mode=NO 
#DHCP_ON=YES
DHCP_ON=NO

#Ad-Hoc mode:YES, Infrastructure network mode:NO
#AD_HOC=YES
AD_HOC=NO

#AP informations
AP_ESSID=dasa_genibo
AP_KEY=1234567890

#AUTH_MODE=OPEN/SHARED/WPAPSK/WPA2PSK
AUTH_MODE=OPEN

#ENC_TYPE=NONE/WEP/TKIP/AES
ENC_TYPE=WEP

#WPAPSK_PW=string

#Board informations

BD_IP=192.168.1.5
BD_GW=192.168.1.1
NET_MASK=255.255.255.0
#TEST_IP=192.168.10.1

#WLAN Driver information
DRIVER=RT2870STA/RT2870STA.dat

# Activating actions
The act. files are located in the action folder on the SD card. Be careful with their launch, the author of the repository is not responsible.
