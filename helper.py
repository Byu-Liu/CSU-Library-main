import os
import json
import random
import base64
import pandas
import logging
import requests
import argparse
import configparser
import urllib.parse

from bs4 import BeautifulSoup
from Cryptodome.Cipher import AES
from Cryptodome.Util.Padding import pad


def randomString(length):
    '''
    获取随机字符串
    :param length:随机字符串长度
    '''
    ret_string = ''
    aes_chars = 'ABCDEFGHJKMNPQRSTWXYZabcdefhijkmnprstwxyz2345678'
    for i in range(length):
        ret_string += random.choice(aes_chars)
    return ret_string


def getAesString(data, key, iv):
    '''
    用AES-CBC方式加密字符串
    :param data: 需要加密的字符串
    :param key: 密钥
    :param iv: 偏移量
    :return: base64格式的加密字符串
    '''
    # 预处理字符串
    data = str.encode(data)
    data = pad(data, AES.block_size)

    # 预处理密钥和偏移量
    key = str.encode(key)
    iv = str.encode(iv)

    # 初始化加密器
    cipher = AES.new(key, AES.MODE_CBC, iv)
    cipher_text = cipher.encrypt(data)

    # 返回的是base64格式的密文
    cipher_b64 = str(base64.b64encode(cipher_text), encoding='utf-8')
    return cipher_b64


class PageError(Exception):
    """Only use fixed, non-sensitive diagnostic messages."""


def checked_page(session, url, params):
    for _ in range(6):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or parsed.netloc not in ('libzw.csu.edu.cn', 'ca.csu.edu.cn'):
            raise PageError('已阻止非 HTTPS 或未确认域名的跳转')
        response = session.get(url, params=params, timeout=(5, 15), allow_redirects=False)
        if response.is_redirect:
            url = urllib.parse.urljoin(response.url, response.headers['Location'])
            params = None
            continue
        if response.status_code != 200:
            raise PageError('页面请求失败，HTTP %d' % response.status_code)
        mime = response.headers.get('Content-Type', '').split(';')[0].strip().lower()
        if mime not in ('text/html', 'application/xhtml+xml'):
            raise PageError('响应不是 HTML 页面')
        if not response.text.strip():
            raise PageError('返回页面为空')
        return response
    raise PageError('页面跳转次数过多')


class CSULibrary(object):

    def __init__(self, userid, password):
        self.userid = userid
        self.password = password
        self.client = requests.Session()
        config = configparser.ConfigParser()
        config.read('config.ini')
        self.campus = eval(config["DATABASE"]["CAMPUS"])
        seat_data = pandas.read_csv(self.campus + '座位表.csv')
        self.seatno = eval(config["DATABASE"]["SEAT"])
        self.area = []
        self.seatid = []
        for s in self.seatno:
            s = int(s) if s.isdigit() else s 
            self.area.append(seat_data[seat_data["NO"] == s].values[0][2])
            self.seatid.append(seat_data[seat_data["NO"] == s].values[0][0])

    def login(self):
        '''
        做任何操作前都要先登录以获得cookie
        '''
        url1 = "https://libzw.csu.edu.cn/cas/index.php"
        params1 = {
            "callback": "https://libzw.csu.edu.cn/home/web/f_second"
        }
        response1 = checked_page(self.client, url1, params1)

        soup = BeautifulSoup(response1.text, 'html.parser')
        if soup.find('form') is None:
            raise PageError('页面没有静态表单，未提交登录信息')
        fields = [soup.find('input', id=key) for key in ('pwdEncryptSalt', 'execution')]
        if any(not field or not field.get('value', '').strip() for field in fields):
            raise PageError('旧版表单字段缺失或为空，未提交登录信息')
        salt, execution = (field['value'] for field in fields)

        url2 = response1.url
        if urllib.parse.urlsplit(url2).netloc != 'ca.csu.edu.cn':
            raise PageError('未到达预期认证站点，未提交登录信息')
        data2 = {
            'username': self.userid,
            'password': getAesString(randomString(64)+self.password, salt, randomString(16)),
            'captcha': '',
            '_eventId': 'submit',
            'cllt': 'userNameLogin',
            'dllt': 'generalLogin',
            'lt': '',
            'execution': execution
        }
        response2 = self.client.post(url2, data=data2, timeout=(5, 15), allow_redirects=False)
        if response2.status_code in (302, 303):
            location = response2.headers.get('Location')
            if not location:
                raise PageError('认证响应缺少跳转地址')
            checked_page(self.client, urllib.parse.urljoin(url2, location), None)
        elif response2.status_code != 200:
            raise PageError('认证响应状态异常，HTTP %d' % response2.status_code)

    def reserve(self):
        '''
        预约指定位置,返回结果消息
        '''
        self.login()

        access_token = requests.utils.dict_from_cookiejar(self.client.cookies)[
            'access_token']

        for i in range(0, len(self.seatid)):
            url = "https://libzw.csu.edu.cn/api.php/spaces/" + \
                str(self.seatid[i])+"/book"
            headers = {
                'Referer': 'https://libzw.csu.edu.cn/home/web/seat/area/1'
            }
            data = {
                'access_token': access_token,
                'userid': self.userid,
                'segment': self.getBookTimeId(i)[1],
                'type': '1',
                'operateChannel': '2'
            }
            response = self.client.post(url, headers=headers, data=data)
            if response.json()['status'] == 1:
                break
        
        logging.info(response.json()['msg'])
        if response.json()['status'] == 0:
            raise Exception(response.json()['msg'])

    def getCurrentUse(self):
        '''
        获取正在使用中的座位或研讨间,返回内容较为复杂,建议自己发包自行查看response
        '''
        url = "https://libzw.csu.edu.cn/api.php/currentuse"
        headers = {
            "Referer": "https://libzw.csu.edu.cn/home/web/seat/area/1"
        }
        params = {
            "user": self.userid
        }
        response = self.client.get(url, headers=headers, params=params)
        if len(response.json()['data']) == 0:
            logging.info("当前没有正在使用中的座位或研讨间")
            os._exit(0)
        return response.json()['data'][0]

    def getBookTimeId(self, i):
        '''
        每天每个区域都有一个独特的bookTimeId(预约时间ID)
        该函数返回今天和明天的bookTimeId
        :param i: area是一个区域数组,i指示我们获取第几位元素的bookTimeId
        '''
        url = "https://libzw.csu.edu.cn/api.php/v3areadays/"+str(self.area[i])
        headers = {
            'Referer': 'https://libzw.csu.edu.cn/home/web/seat/area/1'
        }
        response = self.client.get(url, headers=headers)
        return response.json()["data"]["list"][0]["id"], response.json()["data"]["list"][1]["id"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='CSU图书馆')

    parser.add_argument('--action', type=str, help='操作类型')
    parser.add_argument('--userid', type=str, help='账号')
    parser.add_argument('--password', type=str, help='密码')
    args = parser.parse_args()

    LOG_FORMAT = "%(asctime)s\t%(levelname)s\t%(message)s"
    logging.basicConfig(filename='library.log',
                        level=logging.INFO, format=LOG_FORMAT)

    helper = CSULibrary(args.userid, args.password)
    # 添加异常处理
    try:
        if args.action == 'reserve':
            helper.reserve()
    except Exception as e:
        # 如果需要将异常信息记录在日志中，可以使用下面的代码
        logging.error(f"An error occurred: {str(e)}")
